"""H4A: explicit managed history configuration and safe leaf provisioning.

No runtime/CLI hook in this slice. Selection/digest never creates a store.
Only the future singleton-owning service should call prepare_history_store.
"""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import sys

from .central_history_provision import provision_disposable_history_v2
from .central_history_path import preflight_history_directory
from .central_pki import _trusted_parent, PKIUnavailable
from .central_singleton import _private_directory, _identity
from .central_managed_config import registry_config_digest, validate_maintenance_policy

HISTORY_MODE_ENV = "GLM_CENTRAL_HISTORY"
HISTORY_DIR_ENV = "GLM_CENTRAL_HISTORY_DIR"


@dataclass(frozen=True)
class ManagedHistoryConfig:
    directory: Path

    def __post_init__(self):
        if not isinstance(self.directory, (str, Path)):
            raise ValueError("invalid history directory")
        path = Path(self.directory)
        if (not path.is_absolute() or path == path.parent or ".." in path.parts
                or len(os.fsencode(path)) > 2048 or "\x00" in str(path)):
            raise ValueError("invalid history directory")
        object.__setattr__(self, "directory", path)


def validate_history_location(config, runtime_dir, pki_dir=None):
    if type(config) is not ManagedHistoryConfig:
        raise ValueError("invalid history configuration")
    # Check lexical and resolved overlap, but never replace the original
    # path with its resolved alias: filesystem preflight rejects symlinks.
    excluded = [Path(runtime_dir), Path(__file__).resolve().parents[2]]
    if pki_dir is not None:
        excluded.append(Path(pki_dir))
    for other in excluded:
        if not other.is_absolute():
            raise ValueError("invalid excluded directory")
        for left, right in ((config.directory, other),
                            (config.directory.resolve(), other.resolve())):
            if left == right or left in right.parents or right in left.parents:
                raise ValueError("history directory must be separate")
    return config


def history_from_environment(env, runtime_dir, *, dashboard_port, pki_dir=None):
    """Default OFF. Reject conflicting settings, not silent fallback."""
    mode = env.get(HISTORY_MODE_ENV, "off")
    custom = env.get(HISTORY_DIR_ENV)
    if mode == "off":
        if custom is not None:
            raise ValueError("history directory requires explicit history on")
        return None
    if mode != "on" or type(dashboard_port) is not int or not 1 <= dashboard_port <= 65535:
        raise ValueError("history requires explicit on and managed dashboard")
    if sys.platform != "linux":
        raise ValueError("managed history requires Linux")
    config = ManagedHistoryConfig(Path.home()/".glm-central-history" if custom is None else custom)
    return validate_history_location(config, runtime_dir, pki_dir)


def managed_config_digest(registry, port, *, history=None,
                          maintenance_days=None, maintenance_interval=3600):
    """Preserve legacy identities exactly when history is absent.

    Bind enabled history to explicit transport and original directory.
    This is configuration identity, not a secret or authentication factor.
    """
    validate_maintenance_policy(maintenance_days, maintenance_interval)
    if registry is None and maintenance_days is not None:
        raise ValueError("maintenance requires managed Registry HTTPS")
    legacy = (None if registry is None else registry_config_digest(
        registry, port, maintenance_days=maintenance_days,
        maintenance_interval=maintenance_interval))
    if history is None:
        return legacy
    if type(history) is not ManagedHistoryConfig or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("invalid managed history configuration")
    value = ["central-history-v1", legacy if legacy is not None else ["loopback",port],
             str(history.directory)]
    return hashlib.sha256(json.dumps(value, ensure_ascii=True,
                                     separators=(",",":")).encode("ascii")).hexdigest()


def prepare_history_store(config, runtime_dir, *, pki_dir=None):
    """Explicit safe leaf creation and no-clobber V2 provision.

    No recursive mkdir, chmod of existing objects, deletion, migration or
    recovery. Existing private parent required. Return fixed status only.
    Caller must own the runtime singleton; cooperating store lease is
    acquired separately by the history session before any writes.
    """
    if sys.platform != "linux":
        return "unavailable"
    parent_fd = None
    try:
        validate_history_location(config, runtime_dir, pki_dir)
        root = config.directory
        _trusted_parent(root)
        parent_fd = os.open(root.parent, os.O_RDONLY | os.O_DIRECTORY |
                            os.O_NOFOLLOW | os.O_CLOEXEC)
        initial = os.fstat(parent_fd)
        def current_parent():
            _trusted_parent(root)
            return _identity(root.parent.lstat()) == _identity(initial)
        if not current_parent():
            return "unavailable"
        try:
            os.mkdir(root.name, mode=0o700, dir_fd=parent_fd)
        except FileExistsError:
            pass
        if not current_parent():
            return "unavailable"
        named = os.stat(root.name, dir_fd=parent_fd, follow_symlinks=False)
        if not _private_directory(named) or _identity(root.lstat()) != _identity(named):
            return "unavailable"
        if preflight_history_directory(root) not in ("empty_directory","existing_database"):
            return "unavailable"
        os.fsync(parent_fd)
        result = provision_disposable_history_v2(root)
        if (not current_parent() or _identity(root.lstat()) != _identity(named)
                or not _private_directory(root.lstat())):
            return "unavailable"
        return result
    except (OSError, ValueError, TypeError, RuntimeError, PKIUnavailable):
        return "unavailable"
    finally:
        if parent_fd is not None:
            os.close(parent_fd)
