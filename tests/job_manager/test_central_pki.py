"""Real disposable persistent PKI; no production certificates or network."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys

import pytest

from czjLLM.job_manager import central_pki as pki

pytestmark=pytest.mark.skipif(sys.platform!="linux" or shutil.which("openssl") is None,
                              reason="Linux OpenSSL provisioning required")


def _bytes(directory):
    return {name:(directory/name).read_bytes() for name in pki.FILES}


def test_persistent_identity_concurrent_initialization_and_reuse(tmp_path):
    root=tmp_path/"pki"
    cmd=[sys.executable,"-m","czjLLM.job_manager.central_pki",str(root),"--host","127.0.0.1"]
    children=[subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE) for _ in range(2)]
    try:
        results=[]
        for child in children:
            out,err=child.communicate(timeout=90)
            assert child.returncode==0,err.decode(errors="replace")
            results.append(json.loads(out))
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
    assert results[0]==results[1]
    identity=pki.ensure_server_identity(root,"127.0.0.1")
    saved=_bytes(identity.directory)
    assert results[0]["ca_sha256"]==identity.ca_sha256
    der=ssl.PEM_cert_to_DER_cert(saved["ca.pem"].decode("ascii"))
    assert identity.ca_sha256==hashlib.sha256(der).hexdigest()
    assert pki.ensure_server_identity(root,"127.0.0.1")==identity
    assert _bytes(identity.directory)==saved
    assert (root.stat().st_mode & 0o077)==0
    assert all((identity.directory/name).stat().st_mode & 0o077==0 for name in pki.FILES)
    assert sorted(x.name for x in root.iterdir())==["central-monitor.lock","identity-v1"]
    # Changed requested bind must not silently replace the server or CA.
    with pytest.raises(pki.PKIUnavailable):
        pki.ensure_server_identity(root,"192.168.10.10")
    assert _bytes(identity.directory)==saved
    # Missing/corrupt files, permissive key and symlink are refused in place.
    key=identity.key
    key.chmod(0o644)
    with pytest.raises(pki.PKIUnavailable):
        pki.ensure_server_identity(root,"127.0.0.1")
    key.chmod(0o600)
    key.unlink()
    with pytest.raises(pki.PKIUnavailable):
        pki.ensure_server_identity(root,"127.0.0.1")
    assert not key.exists()
    assert identity.ca.read_bytes()==saved["ca.pem"]
    key.symlink_to(identity.directory/"ca.key")
    with pytest.raises(pki.PKIUnavailable):
        pki.ensure_server_identity(root,"127.0.0.1")
    assert key.is_symlink()
    key.unlink()
    key.write_bytes(saved["ca.key"])
    key.chmod(0o600)
    with pytest.raises(pki.PKIUnavailable):
        pki.ensure_server_identity(root,"127.0.0.1")
    assert key.read_bytes()==saved["ca.key"]


def test_provision_failure_not_published_and_retry(tmp_path,monkeypatch):
    root=tmp_path/"pki"
    original=pki._openssl
    def fail(executable,directory,*args,**kw):
        if args[:2]==("x509","-req"):
            raise pki.PKIUnavailable("injected signing failure")
        return original(executable,directory,*args,**kw)
    monkeypatch.setattr(pki,"_openssl",fail)
    with pytest.raises(pki.PKIUnavailable):
        pki.ensure_server_identity(root,"127.0.0.1")
    assert not (root/pki.IDENTITY).exists()
    assert [x.name for x in root.iterdir()]==["central-monitor.lock"]
    monkeypatch.setattr(pki,"_openssl",original)
    assert pki.ensure_server_identity(root,"127.0.0.1").cert.is_file()


def test_refuse_unsafe_ancestors_or_partial_identity(tmp_path):
    unsafe=tmp_path/"shared"
    unsafe.mkdir(mode=0o777)
    unsafe.chmod(0o777)
    for path in (unsafe/"pki",Path("relative"),tmp_path/"missing"/"pki"):
        with pytest.raises(pki.PKIUnavailable):
            pki.ensure_server_identity(path,"127.0.0.1")
    assert not (unsafe/"pki").exists()
    root=tmp_path/"existing"
    root.mkdir(mode=0o700)
    (root/pki.IDENTITY).mkdir(mode=0o700)
    with pytest.raises(pki.PKIUnavailable):
        pki.ensure_server_identity(root,"127.0.0.1")
    assert not list((root/pki.IDENTITY).iterdir())
    link=tmp_path/"link"
    link.symlink_to(root,target_is_directory=True)
    with pytest.raises(pki.PKIUnavailable):
        pki.ensure_server_identity(link/"pki","127.0.0.1")
    with pytest.raises(pki.PKIUnavailable):
        pki.ensure_server_identity(tmp_path/"public","0.0.0.0")
    assert not (tmp_path/"public").exists()
