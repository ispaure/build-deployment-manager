# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Upload one prepared IPA to TestFlight and assign it to the configured tester groups.

    python -m build_manager.testflight deliver --ipa App.ipa --auth testflight-auth.json \\
        --app-id 123 --bundle-id org.example.app --group-id UUID --notes-file notes.txt --receipt r.json

The project builds and signs the App Store IPA. This step checks the IPA matches
the app, refuses a build number App Store Connect already has, uploads with
`xcrun altool`, waits for processing, then adds tester notes, group assignments
and the beta review submission. The auth file is a protected reference
holding key_id, issuer_id and key_path; its contents never reach logs.

Run as a planned step, it holds the step's io slot for the upload and the App Store Connect
calls only: none while Apple processes the build (step_slots).
"""
import argparse
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import zipfile

from .app_store_connect import AppStoreConnectClient, wait_for_processed_build


def ipa_identity(ipa):
    with zipfile.ZipFile(ipa) as archive:
        names = [name for name in archive.namelist() if re.fullmatch(r'Payload/[^/]+\.app/Info\.plist', name)]
        if len(names) != 1:
            raise ValueError('The IPA must contain exactly one app.')
        info = plistlib.loads(archive.read(names[0]))
    identity = dict(bundle_id=info.get('CFBundleIdentifier'), version=info.get('CFBundleShortVersionString'),
                    build=info.get('CFBundleVersion'))
    if any(not isinstance(value, str) or not value for value in identity.values()):
        raise ValueError('The IPA is missing its bundle ID, version or build number.')
    return identity


def builds(api, app_id, identity):
    return api.list('/v1/builds', **{'filter[app]': app_id, 'filter[version]': identity['build'],
                    'filter[preReleaseVersion.version]': identity['version'],
                    'filter[preReleaseVersion.platform]': 'IOS'})


def includes(api, path, build_id):
    response = api.request('GET', path, params={'limit': 200})
    while True:
        if any(row['id'] == build_id for row in response['data']):
            return True
        following = response.get('links', {}).get('next')
        if not following:
            return False
        response = api.request('GET', following)


def upload(ipa, identity, app_id, auth):
    command = ['xcrun', 'altool', '--upload-package', str(ipa), '--platform', 'ios', '--apple-id', app_id,
               '--bundle-id', identity['bundle_id'], '--bundle-version', identity['build'],
               '--bundle-short-version-string', identity['version'], '--api-key', auth['key_id'],
               '--api-issuer', auth['issuer_id'], '--output-format', 'json']
    process = subprocess.run(command, capture_output=True, timeout=1800,
                             env=dict(os.environ, API_PRIVATE_KEYS_DIR=str(Path(auth['key_path']).parent)))
    if process.returncode:
        try:
            details = json.loads(process.stdout).get('product-errors', [])
            message = '; '.join(str(row.get('message', '')) for row in details if isinstance(row, dict))
        except ValueError:
            message = ''
        raise RuntimeError('Apple rejected the upload' + (': ' + message[:800] if message else '.'))


def tester_groups(api, app_id, external_group_id, internal_group_name, *, external_group_name=''):
    groups = api.list(f'/v1/apps/{app_id}/betaGroups')
    external = next((group for group in groups if group['id'] == external_group_id
                     and group['attributes']['isInternalGroup'] is False), None)
    if external is None:
        raise ValueError('The configured external TestFlight group does not belong to this app.')
    if external_group_name and external['attributes']['name'] != external_group_name:
        raise ValueError('The external TestFlight group name does not match its configured ID.')
    if not internal_group_name:
        return (external,)
    internal = [group for group in groups if group['attributes']['isInternalGroup'] is True
                and group['attributes']['name'] == internal_group_name]
    if len(internal) != 1:
        raise ValueError(f'Expected exactly one internal TestFlight group named {internal_group_name} for this app.')
    return external, internal[0]


def distribute(api, build_id, group_id, notes, *, internal_group_id=None):
    if notes:
        localizations = api.list(f'/v1/builds/{build_id}/betaBuildLocalizations')
        english = [row for row in localizations if row['attributes']['locale'] == 'en-US']
        if english:
            api.request('PATCH', f"/v1/betaBuildLocalizations/{english[0]['id']}", body={'data': {
                'type': 'betaBuildLocalizations', 'id': english[0]['id'], 'attributes': {'whatsNew': notes}}})
        else:
            api.request('POST', '/v1/betaBuildLocalizations', body={'data': {
                'type': 'betaBuildLocalizations', 'attributes': {'locale': 'en-US', 'whatsNew': notes},
                'relationships': {'build': {'data': {'type': 'builds', 'id': build_id}}}}})
    warnings = []
    for recipient in filter(None, (group_id, internal_group_id)):
        path = f'/v1/betaGroups/{recipient}/relationships/builds'
        if not includes(api, path, build_id):
            try:
                api.request('POST', path, body={'data': [{'type': 'builds', 'id': build_id}]})
            except RuntimeError as error:
                # Apple refuses to link an internal group that already gets every build, even
                # when its listing omits hasAccessToAllBuilds. The build is in TestFlight either
                # way, so record the refusal instead of leaving the delivery unknown.
                if recipient != internal_group_id or not str(error).startswith('App Store Connect HTTP 422'):
                    raise
                warnings.append('Internal group not linked: ' + str(error)[:300])
                continue
            if not includes(api, path, build_id):
                raise RuntimeError('Apple has not confirmed the TestFlight group assignment. Reconcile this build before retrying.')
    state = api.request('GET', f'/v1/builds/{build_id}/buildBetaDetail')['data']['attributes']
    result = dict(external_state=state['externalBuildState'], **({'warnings': warnings} if warnings else {}))
    if state['externalBuildState'] == 'READY_FOR_BETA_SUBMISSION':
        try:
            api.request('POST', '/v1/betaAppReviewSubmissions', body={'data': {
                'type': 'betaAppReviewSubmissions',
                'relationships': {'build': {'data': {'type': 'builds', 'id': build_id}}}}})
            result['review'] = 'submitted'
        except RuntimeError as error:
            # Apple reviews one build per train at a time; the group still gets it once approved.
            result['review'] = 'not submitted: ' + str(error)[:300]
    return result


def deliver(args):
    attempt = args.receipt.with_name(args.receipt.stem + '.attempt.json')
    if args.receipt.exists() or attempt.exists():
        raise ValueError('Reconcile the recorded TestFlight upload before retrying.')
    identity = ipa_identity(args.ipa)
    if identity['bundle_id'] != args.bundle_id:
        raise ValueError('The IPA bundle ID is not ' + args.bundle_id + '.')
    auth = json.loads(Path(args.auth).expanduser().read_text())
    api = AppStoreConnectClient(auth)
    app = api.request('GET', f'/v1/apps/{args.app_id}')['data']
    if app['attributes']['bundleId'] != args.bundle_id:
        raise ValueError('App Store Connect app ' + args.app_id + ' is not ' + args.bundle_id + '.')
    groups = tester_groups(api, args.app_id, args.group_id, args.internal_group.strip(),
                           external_group_name=args.external_group.strip())
    if builds(api, args.app_id, identity):
        raise ValueError(f"Build {identity['build']} of {identity['version']} is already on App Store Connect. "
                         'Increase the build number and rebuild.')
    notes = args.notes_file.read_text(encoding='utf-8').strip() if args.notes_file else ''
    group_names = [group['attributes']['name'] for group in groups]
    record = dict(schema=1, app_id=args.app_id, group=group_names[0], groups=group_names, **identity)
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    attempt.write_text(json.dumps(dict(record, status='unknown')))
    upload(args.ipa, identity, args.app_id, auth)
    print(f"Uploaded build {identity['build']}; waiting for Apple to process it.", flush=True)
    from . import step_slots
    # Processing happens at Apple: the step holds no slot of this Mac's while it polls.
    with step_slots.waiting('Waiting for App Store Connect to process the build'):
        build = wait_for_processed_build(api, app_id=args.app_id, number=identity['build'],
                                         version=identity['version'], platform='IOS', timeout=args.wait_minutes * 60,
                                         interval=30, progress=lambda: print('Apple is still processing the build.',
                                                                             flush=True))
    # Apple gives an internal group with access to all builds every processed build and refuses an
    # explicit add ("Cannot add internal group to a build"), so only other internal groups are linked.
    internal_id = (groups[1]['id'] if len(groups) > 1 and not groups[1]['attributes'].get('hasAccessToAllBuilds')
                   else None)
    record.update(build_id=build['id'], **distribute(api, build['id'], args.group_id, notes, internal_group_id=internal_id))
    args.receipt.write_text(json.dumps(dict(record, status='delivered'), indent=2))
    attempt.unlink()
    recipients = ' and '.join(group_names)
    print(f"Build {identity['build']} is in TestFlight for {recipients} ({record['external_state']}).", flush=True)
    for warning in record.get('warnings', ()):
        print('Warning: ' + warning, flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=('deliver',))
    parser.add_argument('--ipa', type=Path, required=True)
    parser.add_argument('--auth', required=True)
    parser.add_argument('--app-id', required=True)
    parser.add_argument('--bundle-id', required=True)
    parser.add_argument('--group-id', required=True)
    parser.add_argument('--external-group', default='', help='Expected name for the external group ID.')
    parser.add_argument('--internal-group', default='', help='Optional internal group name for this app.')
    parser.add_argument('--notes-file', type=Path)
    parser.add_argument('--receipt', type=Path, required=True)
    parser.add_argument('--wait-minutes', type=int, default=45)
    args = parser.parse_args(argv)
    from . import step_slots
    try:
        # Under a step that handed over its slots, hold them only for the upload, not the processing.
        step_slots.start()
        deliver(args)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        from .redaction import Redactor
        print(Redactor()(str(error)), file=sys.stderr)
        return 1
    finally:
        step_slots.stop()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
