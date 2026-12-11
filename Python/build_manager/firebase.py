# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Firebase CLI transport; callers own installation, identities and upload approval."""
import json
from pathlib import Path
import subprocess

from .providers import ProviderOutcomeUnknown


class FirebaseError(RuntimeError):
    """The CLI did not provide a usable response; raw diagnostic output is private."""


class FirebaseCLI:
    def __init__(self, executable, workspace, *, environment=None):
        # A path, or an argument prefix such as [node, firebase.js] for the pinned CLI.
        self.prefix = [str(v) for v in executable] if isinstance(executable, (list, tuple)) else [str(executable)]
        self.executable = self.prefix[0]
        self.workspace = Path(workspace)
        self.environment = environment

    def _json(self, arguments, *, write=False):
        error = ProviderOutcomeUnknown if write else FirebaseError
        message = ('Firebase distribution outcome is unknown; reconcile the recorded attempt before retrying.'
                   if write else 'Firebase access failed; verify authentication, project access and App Distribution setup.')
        try:
            result = subprocess.run(arguments, cwd=self.workspace, env=self.environment,
                                    capture_output=True, text=True)
        except OSError:
            raise error(message) from None
        if result.returncode:
            raise error(message) from None
        try:
            response = json.loads(result.stdout)
            if response.get('status') == 'error':
                raise ValueError('Unsuccessful Firebase response')
            # appdistribution:distribute awaits upload/notes/distribution but
            # returns void (firebase-tools 15.34.0). Its explicit success
            # envelope is a completed CLI command, not a release-resource ID.
            if write and response.get('status') == 'success' and response.get('result') is None:
                return dict(cli_status='success', receipt_kind='completed-command')
            value = response['result']
            if write and (not isinstance(value, dict) or not value):
                raise ValueError('Missing operation receipt')
            return value
        except (ValueError, KeyError, TypeError, AttributeError):
            # CLI logs/responses can include credentials; do not echo them.
            raise error(message) from None

    def query(self, *arguments):
        return self._json([*self.prefix, *arguments, '--json', '--non-interactive'])

    def login(self, *, reauth=False):
        subprocess.run([*self.prefix, 'login', *(['--reauth'] if reauth else [])],
                       cwd=self.workspace, env=self.environment, check=True)

    def distribution_command(self, artifact, *, app_id, group, release_notes, json_output=False):
        return [*self.prefix, 'appdistribution:distribute', str(artifact), '--app', app_id,
                '--groups', group, '--release-notes-file', str(release_notes), '--non-interactive',
                *(['--json'] if json_output else [])]

    def distribute(self, artifact, *, app_id, group, release_notes, capture_result=False):
        command = self.distribution_command(artifact, app_id=app_id, group=group,
            release_notes=release_notes, json_output=capture_result)
        if capture_result:
            return self._json(command, write=True)
        try:
            subprocess.run(command, cwd=self.workspace, env=self.environment, check=True)
        except (OSError, subprocess.SubprocessError):
            raise ProviderOutcomeUnknown('Firebase distribution outcome is unknown; reconcile this operation before retrying.') from None
        return None


def main(argv=None):
    """Distribute one prepared APK/AAB: python -m build_manager.firebase distribute ..."""
    import argparse
    import os
    import sys
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument('action', choices=('distribute',))
    parser.add_argument('--artifact', type=Path, required=True)
    parser.add_argument('--app', required=True)
    parser.add_argument('--project')
    parser.add_argument('--group', required=True)
    parser.add_argument('--notes-file', type=Path, required=True)
    parser.add_argument('--receipt', type=Path, required=True)
    args = parser.parse_args(argv)
    from .firebase_tools import command
    attempt = args.receipt.with_name(args.receipt.stem + '.attempt.json')
    if args.receipt.exists() or attempt.exists():
        print('Reconcile the recorded Firebase distribution before retrying.', file=sys.stderr)
        return 1
    workspace = args.receipt.parent
    workspace.mkdir(parents=True, exist_ok=True)
    attempt.write_text(json.dumps(dict(status='unknown', artifact=str(args.artifact), app=args.app, group=args.group)))
    cli = FirebaseCLI(command(), workspace, environment=dict(os.environ))
    try:
        extra = ['--project', args.project] if args.project else []
        result = cli._json([*cli.distribution_command(args.artifact, app_id=args.app, group=args.group,
                                                      release_notes=args.notes_file, json_output=True), *extra],
                           write=True)
    except ProviderOutcomeUnknown as error:
        print(str(error), file=sys.stderr)
        return 1
    args.receipt.write_text(json.dumps(dict(status='distributed', artifact=str(args.artifact), app=args.app,
                                            group=args.group, result=result), indent=2))
    attempt.unlink()
    print('Distributed to Firebase group ' + args.group + '.', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
