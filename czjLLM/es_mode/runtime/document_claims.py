"""Same-host ownership for legacy Elasticsearch rows awaiting sink ACK."""

from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import socket
import sys
from urllib.parse import urlsplit
from uuid import uuid4

from filelock import FileLock
import psutil

from czjLLM.prompt_pipeline.pending_central import _console_path, _enabled
from czjLLM.utilities.atomic_io import atomic_write_json


def _digest(parts):
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def _pid_scope():
    machine = socket.gethostname()
    if os.name == "nt":
        import winreg

        # Windows psutil reconstructs boot time from wall clock and uptime;
        # independent processes can receive different values in one boot.
        # Use the stable local machine identity. Process creation time in
        # each receipt still distinguishes a reused PID across boots.
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography",
            0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
        ) as key:
            machine_guid, value_type = winreg.QueryValueEx(key, "MachineGuid")
        if value_type != winreg.REG_SZ or not machine_guid:
            raise ValueError("Windows machine identity unavailable")
        return _digest((machine, machine_guid))
    namespace = None
    if sys.platform.startswith("linux"):
        ns = Path("/proc/self/ns/pid").stat()
        namespace = (ns.st_dev, ns.st_ino)
    return _digest((machine, psutil.boot_time(), namespace))



def _host_key(host):
    if isinstance(host, dict):
        return (str(host.get("scheme", "http")), str(host.get("host", "")).lower(),
                int(host.get("port", 9200)), str(host.get("url_prefix", "")).strip("/"))
    url = urlsplit(host if "://" in host else f"http://{host}")
    return (url.scheme, url.hostname or "", url.port or 9200, url.path.strip("/"))


class ESDocumentClaims:
    """A short locked compare-and-set with opaque per-claim ownership.

    State lives under the configured pending console path, independently of
    its legacy best-effort JSON. A dead reservation can be safely replaced.
    Once dispatch is possible, loss of the owner preserves the claim for
    review. TTL, elapsed wait and process death cannot prove sink outcome.
    """

    @classmethod
    def for_context(cls, ctx):
        adapter = getattr(ctx, "_pending_adapter", None)
        cfg = getattr(adapter, "cfg", {})
        if not _enabled(ctx) or not callable(getattr(adapter, "check_claimed_row_pending", None)):
            return None
        outputs = getattr(ctx, "output_cols", None) or [getattr(ctx, "output_col", "")]
        hosts = cfg.get("hosts") or [cfg.get("es_host") or "http://localhost:9200"]
        if isinstance(hosts, str):
            hosts = [hosts]
        identity = (
            sorted(set(_host_key(host) for host in hosts)),
            cfg["src_index"], cfg["tgt_index"],
            cfg.get("id_col") or getattr(ctx, "primary_key", "_id"),
            str(getattr(ctx, "task", "") or ""),
            sorted(set(str(col) for col in outputs)),
            str(getattr(ctx, "expected_execution_fingerprint", "") or ""),
        )
        console = _console_path(ctx)
        return cls(console.with_name(console.name + ".es-claims"), identity)

    def __init__(self, root, identity):
        self.root = root
        self.identity = _digest(identity)
        self.pid = os.getpid()
        self.created = psutil.Process(self.pid).create_time()
        self.scope = _pid_scope()
        self.tokens = {}

    @contextmanager
    def _state(self, pk):
        key = _digest((self.identity, str(pk)))
        path = self.root / (key[:2] + ".json")
        self.root.mkdir(parents=True, exist_ok=True)
        with FileLock(str(path) + ".lock", timeout=1):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                data = {"version": 1, "claims": {}}
            if (not isinstance(data, dict) or type(data.get("version")) is not int
                    or data["version"] != 1
                    or not isinstance(data.get("claims"), dict)):
                raise ValueError("Invalid ES document claim ledger")
            yield path, data, key

    def _is_dead(self, record):
        if record["scope"] != self.scope:
            return False
        try:
            return psutil.Process(record["pid"]).create_time() != record["created"]
        except psutil.NoSuchProcess:
            return True
        except psutil.AccessDenied:
            return False

    def acquire(self, pk):
        with self._state(pk) as (path, data, key):
            claims = data["claims"]
            if key in claims:
                record = claims[key]
                if (not isinstance(record, dict)
                        or record.get("phase") not in ("reserved", "dispatched", "uncertain")
                        or type(record.get("pid")) is not int or record["pid"] <= 0
                        or type(record.get("created")) not in (int, float)
                        or not math.isfinite(record["created"]) or record["created"] <= 0
                        or not isinstance(record.get("scope"), str)
                        or not isinstance(record.get("owner"), str)):
                    raise ValueError("Invalid ES document claim receipt")
                if record["phase"] == "uncertain":
                    return "unconfirmed"
                if not self._is_dead(record):
                    return "active"
                if record["phase"] == "dispatched":
                    return "unconfirmed"
            owner = uuid4().hex
            claims[key] = {
                "owner": owner, "pid": self.pid, "created": self.created,
                "scope": self.scope, "phase": "reserved",
            }
            atomic_write_json(str(path), data)
            self.tokens[str(pk)] = owner
            return "acquired"

    def _update_owned(self, pk, phase):
        with self._state(pk) as (path, data, key):
            claims = data["claims"]
            record = claims.get(key)
            token = self.tokens.get(str(pk))
            if not token or not isinstance(record, dict) or record.get("owner") != token:
                raise RuntimeError("ES document claim owner mismatch")
            if phase is None:
                del claims[key]
            else:
                record["phase"] = phase
            atomic_write_json(str(path), data)
        if phase is None or phase == "uncertain":
            self.tokens.pop(str(pk), None)

    def begin_dispatch(self, pk):
        self._update_owned(pk, "dispatched")

    def release(self, pk):
        self._update_owned(pk, None)

    def retain_uncertain(self, pk):
        self._update_owned(pk, "uncertain")
