# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Sign an unsigned iOS app on this Mac with the project's Apple development signing.

    python -m build_manager.apple_resign UNSIGNED.zip|App.app SIGNED.zip

For apps built where the signing identity must not go, such as the macOS build
machine that runs an older Xcode: the build there stays unsigned
(CODE_SIGNING_ALLOWED=NO) and this step signs the result here. The settings
come from BUILD_MANAGER_SETTINGS, as every command step receives them
(`apple.team`, `apple.bundle_id`, `apple.profile`, `apple.problems`; see
apple_signing). The devices the profile must cover come from
BUILD_MANAGER_IOS_DEVICES.

The profile Xcode's automatic signing resolved is embedded, its entitlements
are applied (the app ID made exact, wildcard values dropped), nested code is
signed inside out with the profile's own development certificate from the
login keychain, and the result is verified before it is zipped. Since build
helper API 1.2 this module delegates to buildkit.signing, which also signs app
extensions and watch apps with their own profiles.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


def unpack(package, directory):
    package = Path(package)
    if package.is_dir() and package.suffix == '.app':
        target = Path(directory) / package.name
        shutil.copytree(package, target, symlinks=True)
        return target
    subprocess.run(['/usr/bin/ditto', '-x', '-k', '--norsrc', '--noextattr', '--noqtn', str(package), str(directory)],
                   check=True)
    apps = [path for path in (*Path(directory).glob('*.app'), *Path(directory).glob('Payload/*.app')) if path.is_dir()]
    if len(apps) != 1:
        raise ValueError('The package must contain exactly one app.')
    return apps[0]


def resign(package, output, *, devices=()):
    """Sign PACKAGE with the step's Apple signing values; the work is buildkit.signing's."""
    from .buildkit import signing
    values = signing.values()
    result = signing.resign(package, output, values, devices=devices)
    app = result['bundles'][-1]
    print(f"Signed {app['bundle_id']} with {result['identity']} and profile {app['profile']} into {output}.", flush=True)
    return dict(bundle_id=app['bundle_id'], team=result['team'], profile=app['profile'], identity=result['identity'],
                nested=len(result['bundles']) - 1, bundles=result['bundles'])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('package', type=Path, help='the unsigned .app, or a ZIP holding it')
    parser.add_argument('output', type=Path, help='the signed app, zipped')
    args = parser.parse_args(argv)
    devices = json.loads(os.environ.get('BUILD_MANAGER_IOS_DEVICES') or '[]')
    resign(args.package, args.output, devices=devices)
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
