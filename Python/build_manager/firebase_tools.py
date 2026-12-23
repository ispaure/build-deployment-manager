# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""A pinned Node and Firebase CLI in the Manager's shared tools cache.

    python -m build_manager.firebase_tools install|status

The cache lives under the per-user Manager cache (on macOS
~/Library/Caches/BuildDeploymentManager/tools/shared), outside every checkout.
Downloads are checksum-pinned. The Firebase sign-in is shared by every Firebase
CLI install, so an existing `firebase login` keeps working.
"""
import argparse
import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from urllib.request import urlopen

NODE_VERSION = '24.24.0'
# From https://nodejs.org/dist/v24.24.0/SHASUMS256.txt
NODE_SHA256 = {
    'darwin-arm64': 'a729e07b7a04780eaf657544ab0a6d6c25a64a06f835cbc4caf50d9fe4126e14',
    'darwin-x64': '584e8ea7a28ae61bd74d550c23883026b6febf7c0def35588a0ff62128875272',
    'linux-arm64': 'b6f6681e3560e4d61ffbcd6686e25640624276f4b6b28015647bbeee0fb9a5a8',
    'linux-x64': 'dde10a3a9dc4b3a942ecd0aef322dd9ed3ad869eebe7988cfba8101efd6ea937',
}
FIREBASE_TOOLS_VERSION = '15.34.0'
DIRECTORY_ENVIRONMENT = 'BUILD_MANAGER_SHARED_TOOLS'


def tools_directory():
    explicit = os.environ.get(DIRECTORY_ENVIRONMENT)
    if explicit:
        return Path(explicit)
    from .registry import cache_directory
    return cache_directory() / 'tools' / 'shared'


def node_platform():
    system = {'darwin': 'darwin', 'linux': 'linux'}.get(sys.platform)
    machine = {'arm64': 'arm64', 'aarch64': 'arm64', 'x86_64': 'x64', 'amd64': 'x64'}.get(platform.machine().lower())
    if not system or not machine:
        raise RuntimeError(f'No pinned Node build for {sys.platform} {platform.machine()}.')
    return f'{system}-{machine}'


def node_home():
    return tools_directory() / f'node-v{NODE_VERSION}'


def node():
    return node_home() / 'bin/node'


def firebase_package():
    return tools_directory() / f'firebase-tools-{FIREBASE_TOOLS_VERSION}/node_modules/firebase-tools'


def firebase_cli():
    return firebase_package() / 'lib/bin/firebase.js'


def command():
    """The argument prefix that runs the pinned Firebase CLI."""
    if not ready():
        raise RuntimeError('The Firebase CLI is not installed. Run: python -m build_manager.firebase_tools install')
    return [str(node()), str(firebase_cli())]


def ready():
    return node().is_file() and firebase_cli().is_file()


def install_node():
    """Download and unpack the pinned Node, checked against its SHASUMS256 entry."""
    target = node_home()
    if (target / 'bin/node').is_file():
        return
    name = f'node-v{NODE_VERSION}-{node_platform()}'
    with TemporaryDirectory(dir=tools_directory()) as directory:
        archive = Path(directory) / f'{name}.tar.gz'
        digest = hashlib.sha256()
        with urlopen(f'https://nodejs.org/dist/v{NODE_VERSION}/{name}.tar.gz', timeout=120) as response, \
                archive.open('wb') as output:
            for chunk in iter(lambda: response.read(1 << 20), b''):
                digest.update(chunk)
                output.write(chunk)
        if digest.hexdigest() != NODE_SHA256[node_platform()]:
            raise RuntimeError(f'Node {NODE_VERSION} download failed its pinned checksum.')
        with tarfile.open(archive) as bundle:
            bundle.extractall(directory, filter='tar')
        os.replace(Path(directory) / name, target)


def _install_firebase():
    if firebase_cli().is_file():
        return
    package = firebase_package().parent.parent
    staging = package.with_name(package.name + '.partial')
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    npm = node_home() / 'lib/node_modules/npm/bin/npm-cli.js'
    subprocess.run([str(node()), str(npm), 'install', '--prefix', str(staging), '--no-fund', '--no-audit',
                    '--omit=dev', f'firebase-tools@{FIREBASE_TOOLS_VERSION}'], check=True,
                   env=dict(os.environ, PATH=f"{node_home() / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}"))
    os.replace(staging, package)


def install():
    tools_directory().mkdir(parents=True, exist_ok=True)
    install_node()
    _install_firebase()
    subprocess.run([*command(), '--version'], check=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=('install', 'status'))
    args = parser.parse_args(argv)
    if args.action == 'install':
        install()
    if not ready():
        print(f'Node or the Firebase CLI is missing from {tools_directory()}.', file=sys.stderr)
        return 1
    print(f'Node {NODE_VERSION} and Firebase CLI {FIREBASE_TOOLS_VERSION} are ready in {tools_directory()}.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
