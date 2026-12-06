"""Explicit, persistent Linux server identity provisioning (CENTRAL-05B1).

No listener, enrollment, automatic renewal or producer-side filesystem writes.
Only a complete, verified identity is published. Never silently replace a CA.
"""
import argparse
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import re
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import math

from czjLLM.job_manager.central_singleton import SingletonLease, SingletonUnavailable
from czjLLM.job_manager.web_monitor_tls import _valid_bind

IDENTITY = "identity-v1"
FILES = ("ca.pem", "ca.key", "server.pem", "server.key")
MAX_FILE_BYTES = 64 * 1024
CA_DAYS = 3650
SERVER_DAYS = 397
_READ_ONLY_CANCEL = ContextVar("pki_read_only_cancel", default=None)


class PKIUnavailable(RuntimeError):
    """No usable, verified server identity. Never fall back to plaintext."""


@dataclass(frozen=True)
class ServerIdentity:
    directory: Path
    ca_sha256: str

    @property
    def ca(self):
        return self.directory / "ca.pem"

    @property
    def cert(self):
        return self.directory / "server.pem"

    @property
    def key(self):
        return self.directory / "server.key"


def _trusted_parent(path):
    # An explicitly selected persistent location, not an automatically chosen
    # directory. Reject symlink ancestors and non-sticky shared writable dirs.
    for parent in path.parents:
        info = parent.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.geteuid())
                or (info.st_mode & 0o022 and not
                    (info.st_uid == 0 and info.st_mode & stat.S_ISVTX))):
            raise PKIUnavailable("unsafe PKI ancestor")


def _private_dir(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077):
        raise PKIUnavailable("unsafe PKI directory")


def _private_file(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_nlink != 1 or info.st_mode & 0o077
            or not 0 < info.st_size <= MAX_FILE_BYTES):
        raise PKIUnavailable("unsafe PKI file")


@contextmanager
def _openssl_read_only_scope(cancel_event):
    """Scope cancellation to read-only status verification in this thread."""
    token = _READ_ONLY_CANCEL.set(cancel_event)
    try:
        yield
    finally:
        _READ_ONLY_CANCEL.reset(token)


def _run_cancellable(command, options, stopped):
    # A trusted OpenSSL executable is a direct child. Always reap it before
    # releasing the caller's PKI lease. Do not signal a process group.
    if stopped.is_set():
        raise PKIUnavailable("OpenSSL operation cancelled")
    deadline = time.monotonic() + 30
    with subprocess.Popen(command, **options) as child:
        try:
            while True:
                if stopped.is_set():
                    raise PKIUnavailable("OpenSSL operation cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise PKIUnavailable("OpenSSL operation failed")
                try:
                    stdout, _ = child.communicate(timeout=min(0.1, remaining))
                except subprocess.TimeoutExpired:
                    continue
                if stopped.is_set():
                    raise PKIUnavailable("OpenSSL operation cancelled")
                if child.returncode != 0:
                    raise PKIUnavailable("OpenSSL operation failed")
                return stdout
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()


def _openssl(executable, directory, *args, capture=False):
    # Operator PATH/executable and same-UID filesystem are trusted. No shell,
    # passphrase prompt, private output logging or inherited descriptors.
    command = [executable, *args]
    options = dict(cwd=directory, stdin=subprocess.DEVNULL,
                   stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, close_fds=True, umask=0o077,
                   env={"PATH":os.defpath, "LANG":"C", "LC_ALL":"C",
                        "OPENSSL_CONF":"/dev/null"})
    try:
        stopped = _READ_ONLY_CANCEL.get()
        if stopped is None:
            # Administrative mutations and maintenance keep existing behavior.
            stdout = subprocess.run(command, **options, check=True, timeout=30).stdout
        else:
            stdout = _run_cancellable(command, options, stopped)
        if capture:
            if len(stdout) > MAX_FILE_BYTES:
                raise PKIUnavailable("unexpected OpenSSL output")
            return stdout
    except (OSError, subprocess.SubprocessError):
        raise PKIUnavailable("OpenSSL operation failed") from None


def _check_pair(executable, directory, name):
    _openssl(executable, directory, "pkey", "-in", name+".key",
             "-passin", "pass:", "-check", "-noout")
    cert_public = _openssl(executable, directory, "x509", "-in", name+".pem",
                           "-pubkey", "-noout", capture=True)
    key_public = _openssl(executable, directory, "pkey", "-in", name+".key",
                          "-passin", "pass:", "-pubout", capture=True)
    if not cert_public or cert_public != key_public:
        raise PKIUnavailable("certificate and key mismatch")


def _single_ca_der(executable, directory):
    # OpenSSL's x509 reader selects the first certificate, while verify
    # accepts a bundle. Require the complete file to represent exactly
    # the one canonical certificate used for policy, key and trust checks.
    raw = (directory/"ca.pem").read_bytes()
    canonical = _openssl(executable, directory, "x509", "-in", "ca.pem",
                         "-outform", "PEM", capture=True)
    if raw.replace(b"\r\n", b"\n").strip(b" \t\r\n") != canonical.strip(b" \t\r\n"):
        raise PKIUnavailable("CA must be a single canonical PEM certificate")
    return _openssl(executable, directory, "x509", "-in", "ca.pem",
                    "-outform", "DER", capture=True)


def _validate_ca(executable, directory, *, client=False):
    _private_dir(directory)
    for name in ("ca.pem", "ca.key"):
        _private_file(directory/name)
    der = _single_ca_der(executable, directory)
    # Explicitly trusted non-CA leaf certificates can pass verify against
    # themselves. Require the generated dedicated root CA extension policy.
    extensions = _openssl(executable, directory, "x509", "-in", "ca.pem",
                          "-noout", "-ext", "basicConstraints,keyUsage,extendedKeyUsage",
                          capture=True)
    lines = [line.strip() for line in extensions.decode("ascii").splitlines()]
    if lines != ["X509v3 Basic Constraints: critical", "CA:TRUE, pathlen:0",
                 "X509v3 Key Usage: critical", "Certificate Sign, CRL Sign",
                 "X509v3 Extended Key Usage:",
                 "TLS Web Client Authentication" if client else "TLS Web Server Authentication"]:
        raise PKIUnavailable("invalid dedicated CA constraints or usage")
    # Dedicated server CA; never automatically use it as the client CA.
    _openssl(executable, directory, "verify", "-x509_strict", "-check_ss_sig",
             "-trusted", "ca.pem", "ca.pem")
    _check_pair(executable, directory, "ca")
    return hashlib.sha256(der).hexdigest()


def _validate(executable, directory, host):
    fingerprint = _validate_ca(executable, directory)
    for name in ("server.pem", "server.key"):
        _private_file(directory/name)
    _openssl(executable, directory, "verify", "-x509_strict", "-check_ss_sig",
             "-purpose", "sslserver", "-verify_ip", host,
             "-trusted", "ca.pem", "server.pem")
    _check_pair(executable, directory, "server")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(directory/"server.pem"), str(directory/"server.key"),
                            password=lambda: b"")
    return ServerIdentity(directory, fingerprint)


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _server_extensions(host):
    return ("[server]\nbasicConstraints=critical,CA:FALSE\n"
            "keyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n"
            "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n"
            "subjectAltName=IP:"+host+"\n")


def _sign_leaf(executable, directory, csr, config):
    _openssl(executable, directory, "x509", "-req", "-sha256", "-in", str(csr),
             "-CA", "ca.pem", "-CAkey", "ca.key", "-set_serial",
             "0x"+secrets.token_hex(16), "-days", str(SERVER_DAYS),
             "-extfile", str(config), "-extensions", "server", "-out", "server.pem")


def _generate(executable, root, target, host):
    # All generated files start private (child umask); temporary work remains
    # in an owner-only directory. Only the lease holder publishes a complete
    # identity. Crash before rename leaves no published partial identity.
    with tempfile.TemporaryDirectory(prefix=".pki-stage-", dir=root) as tmp:
        work = Path(tmp)
        payload = work / IDENTITY
        payload.mkdir(mode=0o700)
        config = work / "openssl.cnf"
        config.write_text(
            "[req]\ndistinguished_name=dn\nprompt=no\n[dn]\nCN=GLM Central\n"
            "[ca]\nbasicConstraints=critical,CA:TRUE,pathlen:0\n"
            "keyUsage=critical,keyCertSign,cRLSign\nextendedKeyUsage=serverAuth\n"
            "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n"
            + _server_extensions(host), encoding="ascii")
        config.chmod(0o600)
        _openssl(executable, payload, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                 "-sha256", "-days", str(CA_DAYS), "-config", str(config),
                 "-extensions", "ca", "-subj", "/CN=GLM Central Server CA",
                 "-keyout", "ca.key", "-out", "ca.pem")
        csr = work/"server.csr"
        _openssl(executable, payload, "req", "-new", "-newkey", "rsa:2048", "-nodes",
                 "-sha256", "-config", str(config), "-subj", "/CN=GLM Central Server",
                 "-keyout", "server.key", "-out", str(csr))
        _sign_leaf(executable, payload, csr, config)
        for name in FILES:
            _private_file(payload/name)
            with (payload/name).open("rb") as fp:
                os.fsync(fp.fileno())
        candidate = _validate(executable, payload, host)
        _sync_dir(payload)
        # Existing name (including an empty or symlink directory) is never
        # replaced. Concurrent same-UID hostile edits are outside scope.
        try:
            target.lstat()
        except FileNotFoundError:
            pass
        else:
            raise PKIUnavailable("identity already exists")
        payload.rename(target)
        _sync_dir(root)
        return ServerIdentity(target, candidate.ca_sha256)


def _settings(directory, host):
    if sys.platform != "linux" or not _valid_bind(host):
        raise PKIUnavailable("Linux private IPv4 required")
    root = Path(directory)
    if not root.is_absolute() or root == root.parent or ".." in root.parts:
        raise PKIUnavailable("absolute PKI directory required")
    executable = shutil.which("openssl")
    if executable is None:
        raise PKIUnavailable("OpenSSL unavailable")
    executable = str(Path(executable).resolve())
    return root, executable


def _acquire(root, *, cancel_event=None):
    """Wait for the existing lease; optional cancellation before acquisition."""
    deadline = time.monotonic() + 20
    while True:
        if cancel_event is not None and cancel_event.is_set():
            raise PKIUnavailable("PKI acquisition cancelled")
        lease = SingletonLease.try_acquire(root)
        if lease is not None:
            if cancel_event is not None and cancel_event.is_set():
                lease.close()
                raise PKIUnavailable("PKI acquisition cancelled")
            return lease
        remaining = deadline-time.monotonic()
        if remaining <= 0:
            raise PKIUnavailable("PKI provisioning busy")
        delay = min(0.05, remaining)
        if cancel_event is None:
            time.sleep(delay)
        else:
            cancel_event.wait(delay)


def ensure_server_identity(directory, host):
    """Provision once, or verify existing identity without mutating key bytes.

    The operator must choose a durable location outside the transient runtime
    directory. A missing entire store cannot be distinguished from first use.
    Never delete or recreate an existing store to repair it.
    """
    root, executable = _settings(directory, host)
    try:
        _trusted_parent(root)
        lease = _acquire(root)
        with lease:
            _private_dir(root)
            target = root/IDENTITY
            try:
                target.lstat()
            except FileNotFoundError:
                return _generate(executable, root, target, host)
            return _validate(executable, target, host)
    except (OSError, ValueError, SingletonUnavailable):
        raise PKIUnavailable("persistent PKI unavailable or invalid") from None


def _renew_leaf_locked(executable, root, target, host, fingerprint):
    # Never issue a leaf that outlives its root. Reserve a small
    # signing/validation margin in addition to the leaf lifetime.
    _openssl(executable, target, "x509", "-in", "ca.pem", "-noout",
             "-checkend", str(SERVER_DAYS*86400+60))
    _private_file(target/"server.key")
    _openssl(executable, target, "pkey", "-in", "server.key",
             "-passin", "pass:", "-check", "-noout")
    # Explicit recovery allows absent or corrupt regular leaf, but
    # refuses unsafe existing locators (including a dangling symlink).
    leaf = target/"server.pem"
    try:
        info = leaf.lstat()
    except FileNotFoundError:
        pass
    else:
        # Old leaf bytes are never reused; allow an empty or
        # otherwise corrupt owner-only regular file to be replaced.
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or info.st_mode & 0o077):
            raise PKIUnavailable("unsafe existing leaf")
    with tempfile.TemporaryDirectory(prefix=".pki-renew-", dir=root) as tmp:
        work=Path(tmp)
        for name in ("ca.pem","ca.key","server.key"):
            dest=work/name
            fd=os.open(dest,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_CLOEXEC,0o600)
            with os.fdopen(fd,"wb") as fp, (target/name).open("rb") as src:
                shutil.copyfileobj(src,fp)
        config=work/"openssl.cnf"
        config.write_text("[req]\ndistinguished_name=dn\nprompt=no\n"
                          "[dn]\nCN=GLM Central\n"+_server_extensions(host),
                          encoding="ascii")
        config.chmod(0o600)
        csr=work/"server.csr"
        _openssl(executable, work, "req", "-new", "-sha256",
                 "-config", str(config), "-key", "server.key", "-passin", "pass:",
                 "-subj", "/CN=GLM Central Server", "-out", str(csr))
        _sign_leaf(executable, work, csr, config)
        candidate=_validate(executable, work, host)
        if not hmac.compare_digest(candidate.ca_sha256,fingerprint):
            raise PKIUnavailable("staged CA mismatch")
        with (work/"server.pem").open("rb") as fp:
            os.fsync(fp.fileno())
        _sync_dir(work)
        os.replace(work/"server.pem",leaf)
        _sync_dir(target)
        return ServerIdentity(target,fingerprint)


def renew_server_identity(directory, host, expected_ca_sha256):
    """Explicit leaf-only renewal/recovery, never create a missing CA/store.

    The server key remains unchanged, so only one published file changes.
    The caller pins the prior independently trusted CA fingerprint.
    """
    if (type(expected_ca_sha256) is not str
            or re.fullmatch(r"[0-9a-f]{64}", expected_ca_sha256) is None):
        raise PKIUnavailable("expected CA fingerprint required")
    root, executable = _settings(directory, host)
    try:
        _trusted_parent(root)
        _private_dir(root)
        with _acquire(root):
            target = root/IDENTITY
            fingerprint = _validate_ca(executable, target)
            if not hmac.compare_digest(fingerprint, expected_ca_sha256):
                raise PKIUnavailable("CA fingerprint mismatch")
            return _renew_leaf_locked(executable, root, target, host, fingerprint)
    except (OSError, ValueError, SingletonUnavailable):
        raise PKIUnavailable("persistent PKI renewal unavailable") from None


@dataclass(frozen=True)
class ServerMaintenance:
    status: str
    ca_sha256: str
    certificate_sha256: str
    not_after: str


def _leaf_state(executable, target):
    """The caller holds the lease and has validated the full identity."""
    raw = (target/"server.pem").read_bytes()
    canonical = _openssl(executable, target, "x509", "-in", "server.pem",
                         "-outform", "PEM", capture=True)
    if raw.replace(b"\r\n", b"\n").strip() != canonical.strip():
        raise PKIUnavailable("server leaf must be a single canonical PEM certificate")
    der = _openssl(executable, target, "x509", "-in", "server.pem",
                   "-outform", "DER", capture=True)
    end = _openssl(executable, target, "x509", "-in", "server.pem",
                   "-enddate", "-noout", capture=True).decode("ascii").strip()
    if not end.startswith("notAfter="):
        raise PKIUnavailable("invalid server leaf expiry")
    date = end[len("notAfter="):]
    return hashlib.sha256(der).hexdigest(), date, ssl.cert_time_to_seconds(date)


def maintain_server_identity(directory, host, expected_ca_sha256, *, renewal_days=30):
    """One explicit maintenance tick; renew only a valid leaf near expiry.

    Validation, threshold decision and publication share the same lease.
    Missing/corrupt/expired identities require explicit recovery; no CA/key
    regeneration or listener reload. No scheduler is started by this function.
    """
    if (type(expected_ca_sha256) is not str
            or not re.fullmatch(r"[0-9a-f]{64}", expected_ca_sha256)
            or type(renewal_days) is not int or not 1 <= renewal_days <= 90):
        raise PKIUnavailable("invalid maintenance policy")
    root, executable = _settings(directory, host)
    try:
        _trusted_parent(root)
        _private_dir(root)
        with _acquire(root):
            target = root/IDENTITY
            identity = _validate(executable, target, host)
            if not hmac.compare_digest(identity.ca_sha256, expected_ca_sha256):
                raise PKIUnavailable("CA fingerprint mismatch")
            leaf_pin, date, expires = _leaf_state(executable, target)
            now = time.time()
            remaining = expires - now
            if not math.isfinite(remaining) or remaining <= 0:
                raise PKIUnavailable("leaf requires explicit recovery")
            if remaining > renewal_days*86400:
                return ServerMaintenance("unchanged", identity.ca_sha256, leaf_pin, date)
            _renew_leaf_locked(executable, root, target, host, identity.ca_sha256)
            new_pin, new_date, new_expiry = _leaf_state(executable, target)
            if new_pin == leaf_pin or new_expiry <= expires:
                raise PKIUnavailable("renewal did not advance leaf")
            return ServerMaintenance("renewed", identity.ca_sha256, new_pin, new_date)
    except (OSError, ValueError, SingletonUnavailable):
        raise PKIUnavailable("server maintenance unavailable") from None


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("--host",default="127.0.0.1")
    modes=parser.add_mutually_exclusive_group()
    modes.add_argument("--renew",action="store_true")
    modes.add_argument("--maintain-days",type=int,help="explicit one-shot renewal threshold (1–90 days)")
    parser.add_argument("--expected-ca-sha256")
    args=parser.parse_args(argv)
    if (args.renew or args.maintain_days is not None) != (args.expected_ca_sha256 is not None):
        parser.error("renew/maintain requires --expected-ca-sha256")
    try:
        if args.maintain_days is not None:
            result=maintain_server_identity(args.directory,args.host,args.expected_ca_sha256,
                                            renewal_days=args.maintain_days)
            print(json.dumps({"schema":1,"status":result.status,"ca_sha256":result.ca_sha256,
                              "certificate_sha256":result.certificate_sha256,"not_after":result.not_after,
                              "listener_reloaded":False}))
            return 0
        if args.renew:
            identity=renew_server_identity(args.directory,args.host,args.expected_ca_sha256)
        else:
            identity=ensure_server_identity(args.directory,args.host)
    except PKIUnavailable:
        print(json.dumps({"schema":1,"status":"unavailable"}))
        return 3
    print(json.dumps({"schema":1,"status":"verified","ca_sha256":identity.ca_sha256}))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
