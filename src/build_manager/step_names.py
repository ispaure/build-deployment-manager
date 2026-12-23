# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Undefined names in the Python files a command project's steps run, found without running them.

A typo in a rarely taken branch, such as a device or release build, otherwise shows only at
the end of a real run. This reads the step's script or ``-m`` module, and the project modules
it imports, with ``symtable``. A module that star-imports, writes ``globals()`` or defines a
module ``__getattr__`` can define names this cannot see, so it is skipped rather than guessed.
Headless and standard library only: it never imports or runs project code.
"""
import ast
import os
import builtins
from pathlib import Path, PurePosixPath
import symtable

MODULE_NAMES = {'__file__', '__name__', '__doc__', '__spec__', '__loader__', '__package__',
                '__builtins__', '__path__', '__cached__', '__annotations__', '__dict__'}
BUILTINS = set(dir(builtins)) | MODULE_NAMES
# Enough to cover a project's own tooling without walking a vendored dependency tree.
MAX_FILES = 200


def undefined_names(source, filename='<source>'):
    """Names a module reads that nothing defines, as ``(line, scope, name)``; None when it can't tell."""
    try:
        tree = ast.parse(source, filename)
        top = symtable.symtable(source, filename, 'exec')
    except (SyntaxError, ValueError):
        return None
    if _dynamic(tree):
        return None
    defined = BUILTINS | {s.get_name() for s in top.get_symbols() if s.is_assigned() or s.is_imported()}

    def declared_global(table):
        for symbol in table.get_symbols():
            if symbol.is_declared_global() and symbol.is_assigned():
                yield symbol.get_name()
        for child in table.get_children():
            yield from declared_global(child)

    defined |= set(declared_global(top))
    missing = []

    def walk(table):
        for symbol in table.get_symbols():
            reads_global = table is top or symbol.is_global()
            if symbol.is_referenced() and reads_global and symbol.get_name() not in defined:
                missing.append((_first_use(tree, table, symbol.get_name()), table.get_name(), symbol.get_name()))
        for child in table.get_children():
            walk(child)

    walk(top)
    return sorted(set(missing))


def _dynamic(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(alias.name == '*' for alias in node.names):
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {'globals', 'vars', 'exec', 'eval'}:
            return True
        if isinstance(node, ast.FunctionDef) and node.name == '__getattr__' and node in tree.body:
            return True
    return False


def _first_use(tree, table, name):
    """The first line reading ``name`` inside the table's scope, else the scope's own line."""
    start = table.get_lineno()
    lines = [node.lineno for node in ast.walk(tree)
             if isinstance(node, ast.Name) and node.id == name and isinstance(node.ctx, ast.Load)]
    after = [line for line in lines if line >= start]
    return min(after or lines or [start])


def step_files(row, source_root, search=(), cache=None):
    """The project Python files one step runs: its script or ``-m`` module and their project imports.

    ``source_root`` is where the step's paths resolve: the captured source, or the checkout
    for a static check. Files outside it are left to their own projects.
    """
    root = Path(source_root).resolve()
    cwd = (root / row.get('cwd', '.')).resolve()
    argv = [_expand(value, root) for value in row.get('argv', ())]
    paths = [cwd] + [Path(_expand(entry, root)) for value in [row.get('environment', {}).get('PYTHONPATH', '')]
                     for entry in value.split(os.pathsep) if entry] + [Path(p) for p in search]
    paths = [p.resolve() for p in paths if p.is_dir() and p.resolve().is_relative_to(root)]
    if not argv or not _python(argv[0]):
        return []
    start = []
    for index, value in enumerate(argv[1:], 1):
        if value == '-m' and index + 1 < len(argv):
            parts = argv[index + 1].split('.')
            # Running a submodule imports each package above it first.
            start = [found for found in [_module('.'.join(parts[:end]), paths) for end in range(1, len(parts) + 1)]
                     if found]
            break
        if value == '-c':
            return []
        if not value.startswith('-'):
            path = (cwd / value).resolve()
            start = [path] if path.suffix == '.py' and path.is_file() and path.is_relative_to(root) else []
            break
    files, pending = [], list(start)
    while pending and len(files) < MAX_FILES:
        path = pending.pop()
        if path in files:
            continue
        files.append(path)
        key = (path, tuple(paths))
        if cache is None or key not in cache:
            imported = _imports(path, paths)
            if cache is None:
                pending.extend(found for found in imported if found not in files)
                continue
            cache[key] = imported
        pending.extend(found for found in cache[key] if found not in files)
    return files


def _expand(value, root):
    for token in ('{source}', '{project}'):
        value = value.replace(token, str(root))
    return value


def _python(executable):
    name = PurePosixPath(executable.replace('\\', '/')).name.lower()
    return executable == '{manager_python}' or name.startswith('python')


def _module(name, paths):
    parts = name.split('.')
    for base in paths:
        for candidate in (base.joinpath(*parts).with_suffix('.py'), base.joinpath(*parts, '__main__.py'),
                          base.joinpath(*parts, '__init__.py')):
            if candidate.is_file():
                return candidate.resolve()
    return None


def _imports(path, paths):
    try:
        tree = ast.parse(path.read_text(encoding='utf-8'), str(path))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return []
    package = path.parent
    found = []
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package
                for _ in range(node.level - 1):
                    base = base.parent
                module = base.joinpath(*(node.module or '').split('.')) if node.module else base
                candidates = [module.with_suffix('.py'), module / '__init__.py']
                candidates += [module / (alias.name + '.py') for alias in node.names]
                found.extend(c.resolve() for c in candidates if c.is_file())
                continue
            names = [node.module] + [node.module + '.' + alias.name for alias in node.names]
        found.extend(module for module in (_module(name, paths) for name in names if name) if module)
    return found


def check_operations(root, descriptor):
    """Warnings for every command operation: ``{operation: ['file:line scope: name', ...]}``."""
    root = Path(root).resolve()
    result, imports, names = {}, {}, {}
    for operation, rows in descriptor.get('commands', {}).get('operations', {}).items():
        warnings = []
        for row in rows:
            for path in step_files(row, root, cache=imports):
                if path not in names:
                    try:
                        names[path] = undefined_names(path.read_text(encoding='utf-8'), str(path))
                    except (OSError, UnicodeDecodeError):
                        names[path] = None
                for line, scope, name in names[path] or ():
                    text = f'{path.relative_to(root).as_posix()}:{line} {scope}: {name}'
                    if text not in warnings:
                        warnings.append(text)
        if warnings:
            result[operation] = warnings
    return result
