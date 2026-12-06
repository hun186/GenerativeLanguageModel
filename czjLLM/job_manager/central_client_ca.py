"""Explicit persistent client-authentication root; no enrollment or listener."""
import argparse
from dataclasses import dataclass
import hmac
import json
import os
from pathlib import Path
import re
import tempfile

from czjLLM.job_manager.central_pki import (
    CA_DAYS, IDENTITY, PKIUnavailable, _acquire, _openssl, _private_dir,
    _private_file, _settings, _sync_dir, _trusted_parent, _validate_ca,
)
from czjLLM.job_manager.central_singleton import SingletonUnavailable

CLIENT_CA = "client-ca-v1"


@dataclass(frozen=True)
class ClientAuthority:
    directory: Path
    ca_sha256: str
    server_ca_sha256: str

    @property
    def ca(self):
        return self.directory/"ca.pem"


def _check_distinct(executable, server, client, server_pin):
    pin = _validate_ca(executable, client, client=True)
    if hmac.compare_digest(pin, server_pin):
        raise PKIUnavailable("client and server CA must differ")
    def public(path):
        return _openssl(executable,path,"x509","-in","ca.pem",
                        "-pubkey","-noout",capture=True)
    if public(server)==public(client):
        raise PKIUnavailable("client and server CA keys must differ")
    return pin


def ensure_client_ca(directory, expected_server_ca_sha256):
    """Require an existing pinned server CA; never replace either root."""
    if (type(expected_server_ca_sha256) is not str or
            re.fullmatch(r"[0-9a-f]{64}",expected_server_ca_sha256) is None):
        raise PKIUnavailable("expected server CA fingerprint required")
    root, executable = _settings(directory,"127.0.0.1")
    try:
        _trusted_parent(root)
        _private_dir(root)
        with _acquire(root):
            server=root/IDENTITY
            server_pin=_validate_ca(executable,server)
            if not hmac.compare_digest(server_pin,expected_server_ca_sha256):
                raise PKIUnavailable("server CA fingerprint mismatch")
            target=root/CLIENT_CA
            try:
                target.lstat()
            except FileNotFoundError:
                pass
            else:
                return ClientAuthority(target,_check_distinct(executable,server,target,server_pin),server_pin)
            with tempfile.TemporaryDirectory(prefix=".client-ca-stage-",dir=root) as tmp:
                work=Path(tmp)
                payload=work/CLIENT_CA
                payload.mkdir(mode=0o700)
                config=work/"openssl.cnf"
                config.write_text(
                    "[req]\ndistinguished_name=dn\nprompt=no\n[dn]\nCN=GLM Central Client CA\n"
                    "[ca]\nbasicConstraints=critical,CA:TRUE,pathlen:0\n"
                    "keyUsage=critical,keyCertSign,cRLSign\nextendedKeyUsage=clientAuth\n"
                    "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n",
                    encoding="ascii")
                config.chmod(0o600)
                _openssl(executable,payload,"req","-x509","-newkey","rsa:2048","-nodes",
                         "-sha256","-days",str(CA_DAYS),"-config",str(config),
                         "-extensions","ca","-subj","/CN=GLM Central Client CA",
                         "-keyout","ca.key","-out","ca.pem")
                pin=_check_distinct(executable,server,payload,server_pin)
                for name in ("ca.pem","ca.key"):
                    _private_file(payload/name)
                    with (payload/name).open("rb") as fp:
                        os.fsync(fp.fileno())
                _sync_dir(payload)
                try:
                    target.lstat()
                except FileNotFoundError:
                    pass
                else:
                    raise PKIUnavailable("client CA already exists")
                payload.rename(target)
                _sync_dir(root)
                return ClientAuthority(target,pin,server_pin)
    except (OSError,ValueError,SingletonUnavailable):
        raise PKIUnavailable("client CA unavailable or invalid") from None


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("--expected-server-ca-sha256",required=True)
    args=parser.parse_args(argv)
    try:
        result=ensure_client_ca(args.directory,args.expected_server_ca_sha256)
    except PKIUnavailable:
        print(json.dumps({"schema":1,"status":"unavailable"}))
        return 3
    print(json.dumps({"schema":1,"status":"verified","client_ca_sha256":result.ca_sha256,
                      "server_ca_sha256":result.server_ca_sha256}))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
