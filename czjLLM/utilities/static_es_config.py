"""Read simple private ES configuration declarations without executing them."""
from __future__ import annotations

import ast
import os
from pathlib import Path
import stat

import yaml

MAX_CONFIG_BYTES = 256 * 1024


def _file_identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def read_stable_config(path: Path) -> str:
    """Best-effort stable local file snapshot; no filenames in exceptions."""
    if not path.is_absolute() or any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("UNVERIFIED_PATH")
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= MAX_CONFIG_BYTES:
        raise ValueError("UNVERIFIED_FILE")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as handle:
        first = os.fstat(handle.fileno())
        if not stat.S_ISREG(first.st_mode) or _file_identity(first) != _file_identity(before):
            raise ValueError("CHANGED")
        raw = handle.read(MAX_CONFIG_BYTES + 1)
        last = os.fstat(handle.fileno())
    after = path.lstat()
    if (len(raw) != before.st_size or len(raw) > MAX_CONFIG_BYTES
            or _file_identity(before) != _file_identity(last)
            or _file_identity(before) != _file_identity(after)):
        raise ValueError("CHANGED")
    return raw.decode("utf-8-sig")


def load_yaml_mapping(text: str):
    class RejectDuplicateLoader(yaml.SafeLoader):
        pass

    def mapping(loader, node):
        pairs = {}
        for knode, vnode in node.value:
            key = loader.construct_object(knode, deep=True)
            if not isinstance(key, str) or key in pairs:
                raise ValueError("NON_UNIQUE_YAML_KEY")
            pairs[key] = loader.construct_object(vnode, deep=True)
        return pairs

    RejectDuplicateLoader.add_constructor(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, mapping
    )
    data = yaml.load(text, Loader=RejectDuplicateLoader)
    if not isinstance(data, dict):
        raise ValueError("UNVERIFIABLE_YAML")
    return data


def _nonpolicy_value_is_static(value: ast.AST, *, os_imported: bool) -> bool:
    # The non-rerun connection fields may be literals or simple stdlib
    # environment reads, never arbitrary Python expressions or calls.
    try:
        ast.literal_eval(value)
        return True
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        pass
    if not os_imported:
        return False
    if (isinstance(value, ast.Subscript)
            and isinstance(value.value, ast.Attribute)
            and isinstance(value.value.value, ast.Name)
            and value.value.value.id == "os" and value.value.attr == "environ"
            and isinstance(value.slice, ast.Constant)
            and isinstance(value.slice.value, str)):
        return True
    if not isinstance(value, ast.Call) or value.keywords:
        return False
    f = value.func
    simple_getenv = (isinstance(f, ast.Attribute)
                     and f.attr == "getenv"
                     and isinstance(f.value, ast.Name) and f.value.id == "os")
    simple_env_get = (isinstance(f, ast.Attribute) and f.attr == "get"
                      and isinstance(f.value, ast.Attribute)
                      and f.value.attr == "environ"
                      and isinstance(f.value.value, ast.Name)
                      and f.value.value.id == "os")
    return (simple_getenv or simple_env_get) and 1 <= len(value.args) <= 2 and all(
        isinstance(a, ast.Constant) and isinstance(a.value, str)
        for a in value.args
    )


def validate_static_module(tree: ast.Module) -> None:
    """Recognize isolated declarations without executing the module."""
    os_imported = False
    for stmt in tree.body:
        if isinstance(stmt, ast.Import):
            if not (len(stmt.names) == 1 and stmt.names[0].name == "os"
                    and stmt.names[0].asname is None):
                raise ValueError("UNVERIFIABLE_MODULE")
            os_imported = True
        elif isinstance(stmt, ast.Expr):
            if not (isinstance(stmt.value, ast.Constant)
                    and isinstance(stmt.value.value, str)):
                raise ValueError("UNVERIFIABLE_MODULE")
        elif isinstance(stmt, ast.Assign):
            # An annotation could execute dynamic Python.
            if len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
                raise ValueError("UNVERIFIABLE_MODULE")
            name, value = stmt.targets[0].id, stmt.value
            if name == "os" or not _nonpolicy_value_is_static(value, os_imported=os_imported):
                raise ValueError("UNVERIFIABLE_MODULE")
        else:
            # Disallow all from-imports, control flow, functions, runtime
            # expression statements, with/try and reflective rebinding.
            raise ValueError("UNVERIFIABLE_MODULE")


def read_python_settings(text: str, names: set[str]) -> dict:
    """Read only requested, unambiguous assignments and their environment values."""
    tree = ast.parse(text)
    validate_static_module(tree)
    selected = {}
    for statement in tree.body:
        if not isinstance(statement, ast.Assign):
            continue
        name = statement.targets[0].id
        if name not in names:
            continue
        if name in selected:
            raise ValueError("AMBIGUOUS_PYTHON_SETTING")
        value = statement.value
        try:
            selected[name] = ast.literal_eval(value)
        except (TypeError, ValueError):
            if isinstance(value, ast.Subscript):
                selected[name] = os.environ[value.slice.value]
            else:
                # Validation permits only the two equivalent environment getters.
                selected[name] = os.getenv(*(arg.value for arg in value.args))
    return selected
