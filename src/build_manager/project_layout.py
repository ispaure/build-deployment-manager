# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""The standard project layout, checked from Git's file lists without running project code.

A project keeps its build steps in ``manager/``, its code in ``src/``, tests in ``tests/``,
documentation in ``docs/``, shared libraries such as commonUtils in ``vendor/``, private
machine files in ignored ``local/`` and scratch in ignored ``tmp/``. ``layout.upstream`` in
``build-project.json`` names the folders and root files of an upstream codebase the project
keeps as it is; the checks leave those alone and source coverage counts them as deliberately
not captured.

``check`` returns findings; check-project reports each as a warning, and ``--strict`` fails
on them. Files are named, never read, except tracked test sources, which are scanned for
reads of checkout-only files.
"""
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
import re
import subprocess

STANDARD = ('manager', 'src', 'tests', 'docs', 'vendor', 'local', 'tmp')
# Always the project's own: never an upstream folder. A port's upstream may own src/, tests/ or docs/.
OURS = ('manager', 'vendor', 'local', 'tmp')
SCRATCH = ('tmp', 'local')
# Tool caches that belong under tmp/: steps get variables that put them there.
CACHES = ('.pytest_cache', '.ruff_cache', '.mypy_cache', '__pycache__', '.hypothesis', '.tox', '.nox', 'htmlcov')
# Names that usually hold credentials. They are named, never opened.
SECRETS = ('*.p8', '*.p12', '*.pfx', '*.mobileprovision', '*.provisionprofile', '*.keychain-db', '*.keystore',
           '*.jks', '*.pem', '*.key', '.env', '.env.*', '*credentials*', '*Credentials*', 'service-account*.json',
           'secrets.json', 'secrets.local.*')
# A test that reads these by path passes in a checkout and fails in a capture, which holds only
# commands.source; and under tmp/, where captures live, git check-ignore calls every path ignored.
GIT_NAMES = ('.git', '.gitignore', '.gitattributes', '.gitmodules')
GIT_FILES = ('.gitignore', '.gitattributes', '.gitmodules')
TEST_FILE = re.compile(r'(^|/)(tests?/|test_[^/]*\.py$|[^/]*_test\.py$)')
SCRIPT_SUFFIXES = ('.py', '.sh', '.command', '.zsh', '.bash', '.rb', '.js', '.mjs', '.ps1')
PLACEHOLDERS = ('{source}/', '{project}/')
TEST_SCAN_BYTES = 1_000_000


FIELDS = {'upstream', 'package_root', 'commonutils'}
SHARED_DEFAULT = 'vendor/commonUtils'


def _relative(value):
    return (isinstance(value, str) and value.strip('/') and not value.startswith('/')
            and '..' not in PurePosixPath(value).parts)


def validate(value):
    """A descriptor's ``layout``: ``{"upstream": [...], "package_root": ".", "commonutils": "path"}``.

    ``package_root: "."`` says the project ships its Python package at the checkout's root, as a
    Blender-style add-on must: root packages are then not asked to move to src/. ``commonutils``
    names where the project keeps commonUtils when it can't be vendor/commonUtils, such as
    inside a package it ships. Both are optional.

    An upstream folder may have a standard name, such as a port's upstream ``src``: the checks
    then leave it alone, and the project's own files inside it are expected. Only the folders
    that are always the project's own (``OURS``) are refused.
    """
    if not isinstance(value, dict) or set(value) - FIELDS:
        raise ValueError('layout holds only upstream, package_root and commonutils.')
    if 'package_root' in value and value['package_root'] != '.':
        raise ValueError('layout.package_root is ".", for a package shipped at the checkout root.')
    if 'commonutils' in value and not (_relative(value['commonutils'])
                                       and PurePosixPath(value['commonutils'].strip('/')).name == 'commonUtils'):
        raise ValueError('layout.commonutils is the checkout-relative folder holding commonUtils, '
                         'such as Lib/commonUtils.')
    upstream = value.get('upstream', [])
    if (not isinstance(upstream, list) or len(set(upstream)) != len(upstream)
            or any(not isinstance(name, str) or not name.strip('/') or name.startswith('/')
                   or '..' in PurePosixPath(name).parts or name.strip('/') in OURS for name in upstream)):
        raise ValueError('layout.upstream lists distinct checkout-relative folders or files, other than '
                         + ', '.join(name + '/' for name in OURS) + ', which are always the project\'s own.')
    return value


def shared_library(descriptor):
    """Where the project keeps commonUtils: vendor/commonUtils unless layout.commonutils names another."""
    return (descriptor.get('layout') or {}).get('commonutils', SHARED_DEFAULT).strip('/')


def upstream(descriptor):
    return tuple(name.strip('/') for name in (descriptor.get('layout') or {}).get('upstream', []))


def within(path, names):
    return any(path == name or path.startswith(name + '/') for name in names)


ROOT_CONSTANT = re.compile(r'[A-Z0-9_]*(ROOT|CHECKOUT|REPO|REPOSITORY)[A-Z0-9_]*')
PATH_METHODS = ('resolve', 'absolute', 'expanduser', 'joinpath', 'with_name', 'with_suffix')
PATH_FUNCTIONS = ('Path', 'PurePath', 'PurePosixPath', 'dirname', 'abspath', 'realpath', 'join', 'normpath', 'fspath',
                  'str')


def _reaches_checkout(text):
    """Whether test source reads Git's files from the checkout it sits in, or runs git check-ignore there.

    A checkout root is ``__file__``, ``Path.cwd()``/``os.getcwd()`` (a run's working folder is the
    capture), an upper-case constant named like one (``ROOT``, ``support.PROJECT_ROOT``), or a name
    or attribute assigned a path derived from a root (``parents[1]``, ``/``, ``os.path.dirname``).
    A Git file joined onto a root (``ROOT / '.gitignore'``, ``os.path.join(ROOT, '.git')``) counts;
    one joined onto a fixture repository in a temporary folder does not. ``git check-ignore``
    counts when it runs without a ``cwd`` or ``-C`` of its own, or with one that is a root.
    """
    import ast
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return False
    names, attributes = set(), set()

    def rooted(node):
        if isinstance(node, ast.Name):
            return node.id == '__file__' or node.id in names or bool(ROOT_CONSTANT.fullmatch(node.id))
        if isinstance(node, ast.Attribute):
            return (node.attr in attributes or bool(ROOT_CONSTANT.fullmatch(node.attr))
                    or node.attr in ('parent', 'parents') and rooted(node.value))
        if isinstance(node, ast.Subscript):
            return rooted(node.value)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            return rooted(node.left)
        if isinstance(node, ast.Call):
            function = node.func
            if isinstance(function, ast.Attribute) and function.attr in ('cwd', 'getcwd'):
                return True
            if isinstance(function, ast.Attribute) and function.attr in PATH_METHODS:
                return rooted(function.value)
            called = function.attr if isinstance(function, ast.Attribute) else getattr(function, 'id', '')
            return called in PATH_FUNCTIONS and bool(node.args) and rooted(node.args[0])
        return False

    assignments = [node for node in ast.walk(tree) if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value]
    for _ in range(3):  # roots derived from roots, a few steps deep
        for node in assignments:
            if rooted(node.value):
                for target in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                    if isinstance(target, ast.Name):
                        names.add(target.id)
                    elif isinstance(target, ast.Attribute):
                        attributes.add(target.attr)

    def git_name(node):
        return (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and PurePosixPath(node.value.strip('/') or '.').parts[:1] in ((name,) for name in GIT_NAMES))

    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and git_name(node.right) and rooted(node.left):
            return True
        if not isinstance(node, ast.Call):
            continue
        function = node.func
        called = function.attr if isinstance(function, ast.Attribute) else getattr(function, 'id', '')
        if called in ('join', 'joinpath') and any(git_name(argument) for argument in node.args):
            base = node.args[0] if called == 'join' else function.value
            if rooted(base):
                return True
        if node.args and isinstance(node.args[0], (ast.List, ast.Tuple)) and any(
                isinstance(item, ast.Constant) and item.value == 'check-ignore' for item in node.args[0].elts):
            argv = node.args[0].elts
            places = [keyword.value for keyword in node.keywords if keyword.arg == 'cwd']
            places += [argv[index + 1] for index, item in enumerate(argv[:-1])
                       if isinstance(item, ast.Constant) and item.value == '-C']
            if not places or any(rooted(place) for place in places):
                return True
    return False


def _git(root, *arguments):
    try:
        found = subprocess.run(['git', '-C', str(root), *arguments], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if found.returncode not in (0, 1):
        return None
    return found


def _names(found):
    return [name for name in found.stdout.decode('utf-8', 'surrogateescape').split('\0') if name]


def _ignored(root, path):
    found = _git(root, 'check-ignore', '-q', '--no-index', path)
    return found is not None and found.returncode == 0


def _step_scripts(descriptor):
    """(operation, step, path, kind, effect) for each project script or ``-m`` package a command step runs."""
    rows = []
    for operation, steps in ((descriptor.get('commands') or {}).get('operations') or {}).items():
        for step in steps if isinstance(steps, list) else ():
            argv = [str(value) for value in step.get('argv', [])] if isinstance(step, dict) else []
            for index, value in enumerate(argv[:4]):
                effect = step.get('effect', 'inherit')
                if value == '-m' and index + 1 < len(argv):
                    rows.append((operation, step.get('id', ''), argv[index + 1].split('.')[0], 'module', effect))
                    break
                for prefix in PLACEHOLDERS:
                    value = value.removeprefix(prefix)
                if '{' in value or value.startswith(('-', '/', '~')) or not value.endswith(SCRIPT_SUFFIXES):
                    continue
                rows.append((operation, step.get('id', ''), value, 'script', effect))
                break
    return rows


def check(root, descriptor):
    """The layout's findings for the checkout at ``root``: ``[{code, message, paths}]``.

    Returns [] outside a Git work tree, where nothing can be told apart.
    """
    root = Path(root)
    found = _git(root, 'ls-files', '-z')
    if found is None or found.returncode != 0:
        return []
    tracked = _names(found)
    kept = upstream(descriptor)
    library = shared_library(descriptor)
    root_package = (descriptor.get('layout') or {}).get('package_root') == '.'
    findings = []

    def report(code, message, paths=()):
        paths = sorted(paths)
        findings.append(dict(code=code, message=message + (': ' + ', '.join(paths[:10]) + (', …' if len(paths) > 10
                                                                                          else '') if paths else ''),
                             paths=paths[:50]))

    # Git won't look past a symlink, so a scratch folder kept elsewhere (a link) is asked about as itself.
    missing = [name + '/' for name in SCRATCH
               if not _ignored(root, name if (Path(root) / name).is_symlink() else name + '/.layout-probe')]
    if missing:
        report('scratch_not_ignored', '.gitignore should ignore the scratch folders', missing)
    scratch = [path for path in tracked if within(path, SCRATCH)]
    if scratch:
        report('tracked_scratch', 'Files under tmp/ or local/ are tracked; keep them out of Git', scratch)

    # Untracked or ignored entries, top level only (one listing each; nothing is walked).
    loose = set()
    for extra in (('--others', '--directory'), ('--others', '--ignored', '--exclude-standard', '--directory')):
        listed = _git(root, 'ls-files', '-z', *extra)
        if listed is not None and listed.returncode == 0:
            loose |= {name.rstrip('/').split('/')[0] for name in _names(listed)}
    top = {path.split('/')[0] for path in tracked}
    entries = {entry.name for entry in root.iterdir()} if root.is_dir() else set()
    stray = sorted(name for name in (entries & loose) - top
                   if not name.startswith('.') and name not in STANDARD and not within(name, kept))
    if stray:
        report('stray_folders', 'Untracked or ignored files at the root belong under tmp/ (scratch) or local/ '
               '(private machine files)', stray)
    caches = [name for name in CACHES if name in entries]
    if caches:
        report('root_caches', 'Tool caches at the root; runs keep them under tmp/, and they can be deleted', caches)

    # Build and delivery logic lives in manager/; a test or smoke step may run the app or its tests.
    allowed = ('manager', 'vendor', *kept)
    outside = []
    for operation, step, path, kind, effect in _step_scripts(descriptor):
        first = PurePosixPath(path).parts[0] if kind == 'script' else path
        if kind == 'module' and not (root / first).is_dir():
            continue  # An installed module, not project code.
        if kind == 'script' and len(PurePosixPath(path).parts) == 1:
            first = path
        if not within(first, (*allowed, *(('src', 'tests') if effect in ('test', 'inspect') else ()))):
            outside.append(f'{operation} / {step}: {path}')
    if outside:
        report('steps_outside_manager', 'Build steps run project code outside manager/ (or vendor/, or '
               'layout.upstream)', outside)

    candidates = _git(root, 'ls-files', '-z', '--cached', '--others', '--exclude-standard')
    names = _names(candidates) if candidates is not None and candidates.returncode == 0 else tracked
    secrets = [path for path in names if not within(path, ('vendor', library, *kept))
               and any(fnmatchcase(PurePosixPath(path).name, pattern) for pattern in SECRETS)]
    if secrets:
        report('secret_names', 'Files named like credentials are tracked or not ignored; keep secrets in '
               'protected references outside the repository', secrets)

    shared = sorted({path[:path.index('commonUtils') + len('commonUtils')] for path in tracked
                     if re.search(r'(^|/)commonUtils(/|$)', path) and not within(path, (library, *kept))})
    if shared:
        report('shared_library_location', f'commonUtils belongs at {library}', shared)

    packages = sorted({path.split('/')[0] for path in tracked
                       if path.count('/') == 1 and path.endswith('/__init__.py')
                       and not root_package and path.split('/')[0] not in STANDARD and not within(path, kept)}
                      | ({'Python'} if 'Python' in top and not within('Python', kept) else set()))
    if packages:
        report('python_outside_src', 'Python packages belong in src/ (or manager/ for build steps), '
               'not at the root or in Python/', [name + '/' for name in packages])

    reads = []
    for path in tracked:
        if not TEST_FILE.search(path) or not path.endswith('.py') or within(path, ('vendor', library, *kept)):
            continue
        try:
            text = (root / path).read_bytes()[:TEST_SCAN_BYTES].decode('utf-8', 'replace')
        except OSError:
            continue
        if _reaches_checkout(text):
            reads.append(path)
    if reads:
        report('checkout_only_reads', 'Tests read .git, .gitignore or .gitattributes, or call git check-ignore. '
               'A capture holds only commands.source, never .git, and under tmp/ every path reads as ignored, '
               'so these depend on how the run was captured, not on the project', reads)
    listed = [name for name in (descriptor.get('commands') or {}).get('source', [])
              if PurePosixPath(name.strip('/')).name in GIT_FILES]
    if listed:
        report('git_files_in_source', 'commands.source lists Git\'s own files, which no step should need; '
               'remove them', listed)
    return findings
