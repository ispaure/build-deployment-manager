"""Whether a project's newest completed run was built from its checkout's latest commit.

Home shows it beside each project, so a project whose newest changes were never built is easy to
spot. Only Git is asked, never the project: the commit and the uncommitted-changes flag each run
recorded (``source`` in result.json) are compared with the checkout's HEAD. When the project
declares the source its runs capture (``commands.source`` and ``commands.excluded`` in
build-project.json), commits that touch none of it are not counted: a documentation change needs
no new build. A submodule a source path lies in counts when its pin moves.
"""
import json
import subprocess
from pathlib import Path


def git(root, *args, timeout=10):
    """Git's output with surrounding blanks removed, or None when Git fails or is missing."""
    try:
        found = subprocess.run(['git', '-C', str(root), *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return found.stdout.strip() if found.returncode == 0 else None


def declared_source(root):
    """The paths a project's runs capture and leave out, from its build-project.json; None when undeclared."""
    try:
        descriptor = json.loads((Path(root) / 'build-project.json').read_text(encoding='utf-8'))
        commands = descriptor['commands']
        source = [str(name).strip('/') for name in commands['source']]
        excluded = [str(name).strip('/') for name in commands.get('excluded', [])]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if not source or not all(source):
        return None
    return source, [name for name in excluded if name]


def pathspecs(root, declared):
    """Git pathspecs for the declared source: its paths, the submodules they lie in, minus what it leaves out."""
    if not declared:
        return []
    source, excluded = declared
    links = set()
    listed = git(root, 'ls-files', '-s')
    for line in (listed or '').splitlines():
        mode, _, rest = line.partition(' ')
        if mode == '160000' and '\t' in rest:
            links.add(rest.split('\t', 1)[1])
    owners = {link for link in links for name in source if name.startswith(link + '/')}
    return ([':(literal)' + name for name in (*source, *sorted(owners))]
            + [':(exclude,glob)' + name for name in excluded])


def newest_built(rows):
    """The newest completed run that recorded the commit it was built from."""
    return next((row for row in rows or () if row.get('status') == 'passed' and row.get('commit')), None)


def freshness(root, rows, declared=None):
    """What Home's Latest changes column shows for one checkout.

    ``state`` is ``current`` (the newest completed run was built from HEAD and nothing is
    uncommitted), ``uncommitted`` (built from HEAD, with changes not committed since or then),
    ``behind`` (``behind`` commits after the one built, ``subjects`` the newest of them),
    ``never`` (no completed run recorded a commit) or ``unknown`` (not a Git checkout).
    """
    head = git(root, 'rev-parse', 'HEAD')
    if not head:
        return dict(state='unknown')
    changed = git(root, 'status', '--porcelain', '--untracked-files=no')
    uncommitted = bool(changed)
    built = newest_built(rows)
    if built is None:
        return dict(state='never', head=head, uncommitted=uncommitted)
    facts = dict(head=head, built=built['commit'], started_at=built.get('started_at', ''),
                 operation=built.get('operation', ''), uncommitted=uncommitted)
    if built['commit'] == head:
        return dict(facts, state='uncommitted' if uncommitted or built.get('dirty') else 'current')
    span = f"{built['commit']}..{head}"
    specs = pathspecs(root, declared)
    count = git(root, 'rev-list', '--count', span, '--', *specs)
    if count is None:  # a commit this checkout no longer has, such as one from a rewritten branch
        return dict(facts, state='behind', behind=None, subjects=[])
    if int(count) == 0:  # only commits outside the captured source
        return dict(facts, state='uncommitted' if uncommitted else 'current')
    subjects = git(root, 'log', '--format=%h %s', '-5', span, '--', *specs) or ''
    return dict(facts, state='behind', behind=int(count), subjects=subjects.splitlines())


def freshness_text(facts):
    """The column's short text."""
    state = (facts or {}).get('state')
    if state == 'current':
        return 'Built'
    if state == 'uncommitted':
        return 'Built · uncommitted changes'
    if state == 'behind':
        count = facts.get('behind')
        if count is None:
            return 'Newer commits not built'
        return f"{count} commit{'s' if count != 1 else ''} not built"
    if state == 'never':
        return 'Never built'
    return '' if facts is None else 'Not a Git checkout'


def freshness_tooltip(facts):
    """The column's tooltip: what was built, and the newest commits that were not."""
    facts = facts or {}
    lines = []
    if facts.get('built'):
        lines.append(f"Newest completed run built {facts['built'][:9]}"
                     + (f" ({facts['operation']})" if facts.get('operation') else ''))
    if facts.get('head'):
        lines.append(f"Checkout is at {facts['head'][:9]}")
    if facts.get('subjects'):
        lines.append('Not built yet:')
        lines += ['  ' + line for line in facts['subjects']]
        if (facts.get('behind') or 0) > len(facts['subjects']):
            lines.append(f"  … and {facts['behind'] - len(facts['subjects'])} more")
    if facts.get('uncommitted'):
        lines.append('The checkout has uncommitted changes.')
    return '\n'.join(lines)


# Sorting: the projects that most need a build come first when the column sorts ascending.
FRESHNESS_ORDER = {'behind': 0, 'never': 1, 'uncommitted': 2, 'current': 3, 'unknown': 4, None: 5}
