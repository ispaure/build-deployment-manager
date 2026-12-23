# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Name the revision a build came from, and stamp it beside the build.

Inside a run, the revision is the one the plan captured, from ``BUILD_MANAGER_SOURCE_*``. A
captured workspace has no ``.git`` of its own and sits inside the live checkout, so Git run
there would describe the live checkout's HEAD instead. Git is asked only when ``root`` is
itself a checkout (it holds ``.git``); otherwise the revision is ``unknown``.

    python -m build_manager.buildkit.build_info revision [--root ROOT]
    python -m build_manager.buildkit.build_info write OUTPUT KIND [--bundle-id ID] [--fact KEY=VALUE ...]
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys

UNKNOWN = 'unknown'
COMMIT, DIRTY, DESCRIBE = 'BUILD_MANAGER_SOURCE_COMMIT', 'BUILD_MANAGER_SOURCE_DIRTY', 'BUILD_MANAGER_SOURCE_DESCRIBE'
KIND = re.compile(r'[a-z0-9][a-z0-9-]{0,63}')


def source(root=None, *, environment=None, run=subprocess.run):
    """``{describe, commit, dirty, origin}``: origin is plan, checkout or unknown."""
    environment = os.environ if environment is None else environment
    describe = environment.get(DESCRIBE, '').strip()
    commit = environment.get(COMMIT, '').strip()
    if describe or commit:
        dirty = environment.get(DIRTY, '').strip() == '1'
        return dict(describe=describe or commit[:12] + ('-dirty' if dirty else ''), commit=commit or None,
                    dirty=dirty, origin='plan')
    root = Path(root or os.getcwd())
    if (root / '.git').exists():
        def git(*arguments):
            found = run(['git', *arguments], cwd=root, capture_output=True, text=True, timeout=60)
            return found.stdout.strip() if found.returncode == 0 else ''
        try:
            described, head = git('describe', '--always', '--dirty'), git('rev-parse', 'HEAD')
        except (OSError, subprocess.SubprocessError):
            described = head = ''
        if described:
            return dict(describe=described, commit=head or None, dirty=described.endswith('-dirty'),
                        origin='checkout')
    return dict(describe=UNKNOWN, commit=None, dirty=None, origin='unknown')


def revision(root=None, **options):
    """What a build came from, as ``git describe`` words it; ``unknown`` when that cannot be told."""
    return source(root, **options)['describe']


def write(output, kind, *, bundle_id=None, root=None, environment=None, clock=None, **facts):
    """Write ``build-info-<kind>.json`` in ``output``: the revision, when, and any other facts."""
    if not isinstance(kind, str) or not KIND.fullmatch(kind):
        raise ValueError('A build-info kind is lowercase letters, digits and hyphens, such as "device".')
    found = source(root, environment=environment)
    data = dict(kind=kind, revision=found['describe'], commit=found['commit'], dirty=found['dirty'],
                revision_origin=found['origin'],
                built_at=(clock or (lambda: datetime.now(timezone.utc)))().isoformat(timespec='seconds'))
    if bundle_id:
        data['bundle_id'] = bundle_id
    clash = set(facts) & set(data)
    if clash:
        raise ValueError('Build-info facts cannot replace ' + ', '.join(sorted(clash)) + '.')
    data.update(facts)
    path = Path(output) / f'build-info-{kind}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + '.partial')
    partial.write_text(json.dumps(data, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    os.replace(partial, path)
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m build_manager.buildkit.build_info',
                                     description='Name and stamp the revision a build came from.')
    commands = parser.add_subparsers(dest='command', required=True)
    named = commands.add_parser('revision', help='Print the revision a build here would come from')
    named.add_argument('--root', help='The checkout, if it is not the current folder')
    stamp = commands.add_parser('write', help='Write build-info-KIND.json in OUTPUT')
    stamp.add_argument('output')
    stamp.add_argument('kind')
    stamp.add_argument('--bundle-id')
    stamp.add_argument('--root', help='The checkout, if it is not the current folder')
    stamp.add_argument('--fact', action='append', default=[], metavar='KEY=VALUE', help='Another fact to record')
    args = parser.parse_args(argv)
    if args.command == 'revision':
        print(revision(args.root), flush=True)
        return 0
    facts = {}
    for fact in args.fact:
        key, separator, value = fact.partition('=')
        if not separator or not key:
            parser.error(f'Give facts as KEY=VALUE; got {fact!r}.')
        facts[key] = value
    try:
        path = write(args.output, args.kind, bundle_id=args.bundle_id, root=args.root, **facts)
    except (OSError, ValueError) as error:
        print(json.dumps(dict(status='failed', error=str(error))), flush=True)
        return 1
    print(json.dumps(dict(status='passed', path=str(path))), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
