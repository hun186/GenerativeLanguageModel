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

def test_pki_rejects_self_trusted_non_ca_and_corrupt_private_components(tmp_path):
    identity=pki.ensure_server_identity(tmp_path/"pki","127.0.0.1")
    saved=_bytes(identity.directory)
    # A genuine self-signed non-CA leaf, not a leaf signed by another CA.
    # This is trusted explicitly by the old verification calls.
    fixture=tmp_path/"non-ca"
    fixture.mkdir(mode=0o700)
    pki._openssl(shutil.which("openssl"),fixture,"req","-x509","-newkey","rsa:2048",
                 "-nodes","-sha256","-days","2","-subj","/CN=Self Signed Leaf",
                 "-keyout","leaf.key","-out","leaf.pem",
                 "-addext","basicConstraints=critical,CA:FALSE",
                 "-addext","keyUsage=critical,digitalSignature,keyEncipherment",
                 "-addext","extendedKeyUsage=serverAuth",
                 "-addext","subjectAltName=IP:127.0.0.1")
    for name in ("ca","server"):
        for suffix in ("pem","key"):
            (identity.directory/(name+"."+suffix)).write_bytes((fixture/("leaf."+suffix)).read_bytes())
    rejected=_bytes(identity.directory)
    # Demonstrate the pre-fix trust-anchor verification alone accepts it.
    pki._openssl(shutil.which("openssl"),identity.directory,"verify","-x509_strict",
                 "-check_ss_sig","-trusted","ca.pem","ca.pem")
    pki._openssl(shutil.which("openssl"),identity.directory,"verify","-x509_strict",
                 "-check_ss_sig","-purpose","sslserver","-verify_ip","127.0.0.1",
                 "-trusted","ca.pem","server.pem")
    with pytest.raises(pki.PKIUnavailable):
        pki.ensure_server_identity(tmp_path/"pki","127.0.0.1")
    assert _bytes(identity.directory)==rejected
    for name,content in saved.items():
        (identity.directory/name).write_bytes(content)
    assert pki.ensure_server_identity(tmp_path/"pki","127.0.0.1")==identity
    executable=shutil.which("openssl")
    for name in ("ca","server"):
        key=identity.directory/(name+".key")
        raw=subprocess.check_output([executable,"rsa","-in",str(key),"-traditional",
                                     "-outform","DER"],stderr=subprocess.DEVNULL,timeout=30)
        # Last PKCS#1 INTEGER is the CRT coefficient, not the public modulus.
        damaged=raw[:-1]+bytes([raw[-1]^1])
        # Let OpenSSL serialize the disposable corrupt DER fixture. No PEM
        # credential marker or key material is embedded in repository text.
        damaged_der=tmp_path/"damaged.der"
        damaged_der.write_bytes(damaged)
        damaged_der.chmod(0o600)
        subprocess.run([executable,"rsa","-inform","DER","-in",str(damaged_der),
                        "-traditional","-out",str(key)],check=True,
                       stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30)
        pem=key.read_bytes()
        damaged_der.unlink()
        def public():
            return subprocess.check_output([executable,"pkey","-in",str(key),"-pubout"],
                                           stderr=subprocess.DEVNULL,timeout=30)
        original_public=subprocess.check_output([executable,"x509","-in",
                         str(identity.directory/(name+".pem")),"-pubkey","-noout"],timeout=30)
        assert public()==original_public
        with pytest.raises(pki.PKIUnavailable):
            pki.ensure_server_identity(tmp_path/"pki","127.0.0.1")
        assert key.read_bytes()==pem
        key.write_bytes(saved[name+".key"])
    assert _bytes(identity.directory)==saved

def test_explicit_leaf_renewal_preserves_trust_and_key(tmp_path):
    root=tmp_path/"pki"
    identity=pki.ensure_server_identity(root,"127.0.0.1")
    old=_bytes(identity.directory)
    with pytest.raises(pki.PKIUnavailable):
        pki.renew_server_identity(root,"192.168.10.10","0"*64)
    assert _bytes(identity.directory)==old
    renewed=pki.renew_server_identity(root,"192.168.10.10",identity.ca_sha256)
    assert renewed==identity
    new=_bytes(identity.directory)
    assert new["server.pem"]!=old["server.pem"]
    for name in ("ca.pem","ca.key","server.key"):
        assert new[name]==old[name]
    assert pki.ensure_server_identity(root,"192.168.10.10")==identity
    with pytest.raises(pki.PKIUnavailable):
        pki.ensure_server_identity(root,"127.0.0.1")
    # Explicit recovery of a missing leaf, not implicit CA replacement.
    identity.cert.unlink()
    with pytest.raises(pki.PKIUnavailable):
        pki.ensure_server_identity(root,"192.168.10.10")
    assert pki.renew_server_identity(root,"192.168.10.10",identity.ca_sha256)==identity
    for name in ("ca.pem","ca.key","server.key"):
        assert (identity.directory/name).read_bytes()==old[name]
    assert pki.ensure_server_identity(root,"192.168.10.10")==identity
    identity.cert.write_bytes(b"")
    with pytest.raises(pki.PKIUnavailable):
        pki.ensure_server_identity(root,"192.168.10.10")
    assert pki.renew_server_identity(root,"192.168.10.10",identity.ca_sha256)==identity
    assert pki.ensure_server_identity(root,"192.168.10.10")==identity
    for name in ("ca.pem","ca.key","server.key"):
        assert (identity.directory/name).read_bytes()==old[name]


def test_leaf_renewal_failure_never_replaces_verified_identity(tmp_path,monkeypatch):
    root=tmp_path/"pki"
    identity=pki.ensure_server_identity(root,"127.0.0.1")
    saved=_bytes(identity.directory)
    original=pki._sign_leaf
    def fail(*args):
        raise pki.PKIUnavailable("injected signing failure")
    monkeypatch.setattr(pki,"_sign_leaf",fail)
    with pytest.raises(pki.PKIUnavailable):
        pki.renew_server_identity(root,"127.0.0.1",identity.ca_sha256)
    assert _bytes(identity.directory)==saved
    assert sorted(p.name for p in root.iterdir())==["central-monitor.lock","identity-v1"]
    monkeypatch.setattr(pki,"_sign_leaf",original)
    missing=tmp_path/"missing"
    with pytest.raises(pki.PKIUnavailable):
        pki.renew_server_identity(missing,"127.0.0.1",identity.ca_sha256)
    assert not missing.exists()
    identity.key.unlink()
    with pytest.raises(pki.PKIUnavailable):
        pki.renew_server_identity(root,"127.0.0.1",identity.ca_sha256)
    assert not identity.key.exists()
    assert identity.ca.read_bytes()==saved["ca.pem"]
    assert identity.cert.read_bytes()==saved["server.pem"]

def test_client_ca_concurrent_pinned_provision_and_role_separation(tmp_path):
    from czjLLM.job_manager import central_client_ca as client
    root=tmp_path/"pki"
    server=pki.ensure_server_identity(root,"127.0.0.1")
    original=_bytes(server.directory)
    with pytest.raises(pki.PKIUnavailable):
        client.ensure_client_ca(root,"0"*64)
    assert not (root/client.CLIENT_CA).exists()
    cmd=[sys.executable,"-m","czjLLM.job_manager.central_client_ca",str(root),
         "--expected-server-ca-sha256",server.ca_sha256]
    children=[subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE) for _ in range(2)]
    try:
        replies=[]
        for child in children:
            out,err=child.communicate(timeout=90)
            assert child.returncode==0,err.decode(errors="replace")
            replies.append(json.loads(out))
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
    assert replies[0]==replies[1]
    ca=client.ensure_client_ca(root,server.ca_sha256)
    assert ca.ca_sha256==replies[0]["client_ca_sha256"]!=server.ca_sha256
    assert _bytes(server.directory)==original
    saved={name:(ca.directory/name).read_bytes() for name in ("ca.pem","ca.key")}
    assert client.ensure_client_ca(root,server.ca_sha256)==ca
    assert all((ca.directory/name).read_bytes()==value for name,value in saved.items())
    assert all((ca.directory/name).stat().st_mode & 0o077==0 for name in saved)
    executable=shutil.which("openssl")
    # Issue a disposable client leaf under the client CA and verify strict purpose.
    # This fixture is not a production enrollment API.
    work=tmp_path/"client-fixture";work.mkdir(mode=0o700)
    pki._openssl(executable,work,"req","-new","-newkey","rsa:2048","-nodes",
                 "-subj","/CN=Fixture Operator","-keyout","leaf.key","-out","leaf.csr")
    ext=work/"leaf.ext"
    ext.write_text("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=clientAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n")
    pki._openssl(executable,work,"x509","-req","-in","leaf.csr","-CA",str(ca.ca),
                 "-CAkey",str(ca.directory/"ca.key"),"-set_serial","1","-days","2",
                 "-extfile",str(ext),"-out","leaf.pem")
    pki._openssl(executable,work,"verify","-x509_strict","-purpose","sslclient",
                 "-trusted",str(ca.ca),"leaf.pem")
    with pytest.raises(pki.PKIUnavailable):
        pki._openssl(executable,work,"verify","-x509_strict","-purpose","sslclient",
                     "-trusted",str(server.ca),"leaf.pem")
    with pytest.raises(pki.PKIUnavailable):
        pki._openssl(executable,work,"verify","-x509_strict","-purpose","sslserver",
                     "-trusted",str(ca.ca),"leaf.pem")
    # Copying the server root into the client store must fail in place.
    for name in saved:
        (ca.directory/name).write_bytes(original[name])
    with pytest.raises(pki.PKIUnavailable):
        client.ensure_client_ca(root,server.ca_sha256)
    assert all((ca.directory/name).read_bytes()==original[name] for name in saved)
    assert _bytes(server.directory)==original


def test_client_ca_missing_partial_and_sign_failure(tmp_path,monkeypatch):
    from czjLLM.job_manager import central_client_ca as client
    absent=tmp_path/"absent"
    with pytest.raises(pki.PKIUnavailable):
        client.ensure_client_ca(absent,"0"*64)
    assert not absent.exists()
    root=tmp_path/"pki"
    server=pki.ensure_server_identity(root,"127.0.0.1")
    original=_bytes(server.directory)
    target=root/client.CLIENT_CA
    target.mkdir(mode=0o700)
    with pytest.raises(pki.PKIUnavailable):
        client.ensure_client_ca(root,server.ca_sha256)
    assert not list(target.iterdir())
    target.rmdir()
    original_openssl=client._openssl
    def fail(executable,directory,*args,**kwargs):
        if args[:2]==("req","-x509"):
            raise pki.PKIUnavailable("injected signing failure")
        return original_openssl(executable,directory,*args,**kwargs)
    monkeypatch.setattr(client,"_openssl",fail)
    with pytest.raises(pki.PKIUnavailable):
        client.ensure_client_ca(root,server.ca_sha256)
    assert not target.exists()
    assert _bytes(server.directory)==original
    monkeypatch.setattr(client,"_openssl",original_openssl)
    assert client.ensure_client_ca(root,server.ca_sha256).ca.is_file()


def test_ca_bundle_cannot_change_trust_anchor(tmp_path):
    a_root, b_root = tmp_path/"a", tmp_path/"b"
    a = pki.ensure_server_identity(a_root, "127.0.0.1")
    b = pki.ensure_server_identity(b_root, "127.0.0.1")
    original = _bytes(a.directory)
    other = _bytes(b.directory)
    assert a.ca_sha256 != b.ca_sha256
    executable = shutil.which("openssl")
    a.ca.write_bytes(original["ca.pem"] + other["ca.pem"])
    a.cert.write_bytes(other["server.pem"])
    a.key.write_bytes(other["server.key"])
    # Reproduce the old split trust check with two real independent roots.
    pki._openssl(executable, a.directory, "verify", "-x509_strict",
                 "-check_ss_sig", "-purpose", "sslserver", "-verify_ip",
                 "127.0.0.1", "-trusted", "ca.pem", "server.pem")
    rejected = _bytes(a.directory)
    with pytest.raises(pki.PKIUnavailable):
        pki.ensure_server_identity(a_root, "127.0.0.1")
    assert _bytes(a.directory) == rejected
    for name, value in original.items():
        (a.directory/name).write_bytes(value)
    for extra in (original["ca.pem"], b"unexpected trailing content"):
        a.ca.write_bytes(original["ca.pem"] + extra)
        rejected = _bytes(a.directory)
        with pytest.raises(pki.PKIUnavailable):
            pki.ensure_server_identity(a_root, "127.0.0.1")
        assert _bytes(a.directory) == rejected
    a.ca.write_bytes(original["ca.pem"].replace(b"\n", b"\r\n"))
    assert pki.ensure_server_identity(a_root, "127.0.0.1") == a
    a.ca.write_bytes(original["ca.pem"])
    assert _bytes(a.directory) == original


def test_renewal_refuses_bundled_server_root(tmp_path):
    root = tmp_path/"pki"
    a = pki.ensure_server_identity(root, "127.0.0.1")
    a.ca.write_bytes(a.ca.read_bytes() * 2)
    rejected = _bytes(a.directory)
    with pytest.raises(pki.PKIUnavailable):
        pki.renew_server_identity(root, "127.0.0.1", a.ca_sha256)
    assert _bytes(a.directory) == rejected


def test_client_ca_refuses_bundles_in_either_role(tmp_path):
    from czjLLM.job_manager import central_client_ca as client
    root = tmp_path/"pki"
    server = pki.ensure_server_identity(root, "127.0.0.1")
    ca = client.ensure_client_ca(root, server.ca_sha256)
    original = ca.ca.read_bytes()
    ca.ca.write_bytes(original + original)
    rejected = ca.ca.read_bytes()
    with pytest.raises(pki.PKIUnavailable):
        client.ensure_client_ca(root, server.ca_sha256)
    assert ca.ca.read_bytes() == rejected
    ca.ca.write_bytes(original)
    server.ca.write_bytes(server.ca.read_bytes() * 2)
    rejected_server = _bytes(server.directory)
    with pytest.raises(pki.PKIUnavailable):
        client.ensure_client_ca(root, server.ca_sha256)
    assert _bytes(server.directory) == rejected_server
    assert ca.ca.read_bytes() == original


@pytest.fixture
def enrollment_store(tmp_path):
    from czjLLM.job_manager import central_client_ca as client
    root = tmp_path/"pki"
    server = pki.ensure_server_identity(root, "127.0.0.1")
    ca = client.ensure_client_ca(root, server.ca_sha256)
    work = tmp_path/"operator-device"
    work.mkdir(mode=0o700)
    pki._openssl(shutil.which("openssl"), work, "req", "-new", "-newkey",
                 "rsa:2048", "-nodes", "-subj", "/CN=Untrusted",
                 "-addext", "basicConstraints=CA:TRUE",
                 "-addext", "extendedKeyUsage=serverAuth",
                 "-addext", "subjectAltName=DNS:untrusted.invalid",
                 "-keyout", "device.key", "-out", "device.csr")
    return root, server, ca, work


def test_operator_enrollment_role_and_private_key_boundary(enrollment_store):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    root, server, ca, work = enrollment_store
    original = _bytes(server.directory)
    ca_original = {n:(ca.directory/n).read_bytes() for n in ("ca.pem", "ca.key")}
    key = (work/"device.key").read_bytes()
    csr = (work/"device.csr").read_bytes()
    result = enroll.enroll_operator(root, "operator-1", csr, server.ca_sha256, ca.ca_sha256)
    record = json.loads((result.directory/"registration.json").read_text())
    assert record["operator_id"] == "operator-1"
    assert record["serial"] == result.serial
    assert record["certificate_sha256"] == result.certificate_sha256
    assert record["client_ca_sha256"] == ca.ca_sha256
    assert record["server_ca_sha256"] == server.ca_sha256
    assert hashlib.sha256(ssl.PEM_cert_to_DER_cert(result.certificate.read_text())).hexdigest() == result.certificate_sha256
    assert sorted(p.name for p in result.directory.iterdir()) == ["certificate.pem", "registration.json"]
    assert all(p.stat().st_mode & 0o077 == 0 for p in result.directory.iterdir())
    exe = shutil.which("openssl")
    assert pki._openssl(exe, result.directory, "x509", "-in", "certificate.pem",
                        "-subject", "-nameopt", "RFC2253", "-noout", capture=True).strip() == b"subject=CN=operator-1"
    assert b"untrusted.invalid" not in pki._openssl(exe, result.directory, "x509",
                        "-in", "certificate.pem", "-text", "-noout", capture=True)
    pki._openssl(exe, result.directory, "verify", "-x509_strict", "-purpose", "sslclient",
                 "-trusted", str(ca.ca), "certificate.pem")
    for trust, purpose in ((server.ca, "sslclient"), (ca.ca, "sslserver")):
        with pytest.raises(pki.PKIUnavailable):
            pki._openssl(exe, result.directory, "verify", "-x509_strict", "-purpose",
                         purpose, "-trusted", str(trust), "certificate.pem")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_cert_chain(str(result.certificate), str(work/"device.key"))
    saved = {p.name:p.read_bytes() for p in result.directory.iterdir()}
    with pytest.raises(pki.PKIUnavailable):
        enroll.enroll_operator(root, "operator-1", csr, server.ca_sha256, ca.ca_sha256)
    assert {p.name:p.read_bytes() for p in result.directory.iterdir()} == saved
    assert (work/"device.key").read_bytes() == key
    assert _bytes(server.directory) == original
    assert {n:(ca.directory/n).read_bytes() for n in ca_original} == ca_original


def test_operator_enrollment_refuses_invalid_inputs_and_failure(enrollment_store, monkeypatch):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    root, server, ca, work = enrollment_store
    csr = (work/"device.csr").read_bytes()
    exe = shutil.which("openssl")
    der = pki._openssl(exe, work, "req", "-in", "device.csr", "-outform", "DER", capture=True)
    (work/"damaged.der").write_bytes(der[:-1]+bytes([der[-1]^1]))
    pki._openssl(exe, work, "req", "-inform", "DER", "-in", "damaged.der", "-out", "damaged.csr")
    pki._openssl(exe, work, "req", "-new", "-newkey", "rsa:1024", "-nodes",
                 "-subj", "/CN=Weak", "-keyout", "weak.key", "-out", "weak.csr")
    for op, data, s, c in (
        ("../escape", csr, server.ca_sha256, ca.ca_sha256),
        ("operator-1", csr, "0"*64, ca.ca_sha256),
        ("operator-1", csr, server.ca_sha256, "0"*64),
        ("operator-1", csr+csr, server.ca_sha256, ca.ca_sha256),
        ("operator-1", b"invalid", server.ca_sha256, ca.ca_sha256),
        ("operator-1", (work/"damaged.csr").read_bytes(), server.ca_sha256, ca.ca_sha256),
        ("operator-1", (work/"weak.csr").read_bytes(), server.ca_sha256, ca.ca_sha256),
        ("operator-1", b"x"*(pki.MAX_FILE_BYTES+1), server.ca_sha256, ca.ca_sha256),
    ):
        with pytest.raises(pki.PKIUnavailable):
            enroll.enroll_operator(root, op, data, s, c)
        assert not (root/enroll.REGISTRY).exists()
    original = enroll._openssl
    def fail(executable, directory, *args, **kwargs):
        if args[:2] == ("x509", "-req"):
            raise pki.PKIUnavailable("injected signing failure")
        return original(executable, directory, *args, **kwargs)
    monkeypatch.setattr(enroll, "_openssl", fail)
    with pytest.raises(pki.PKIUnavailable):
        enroll.enroll_operator(root, "operator-1", csr, server.ca_sha256, ca.ca_sha256)
    assert not (root/enroll.REGISTRY).exists()
    assert not list(root.glob(".operator-stage-*"))
    monkeypatch.setattr(enroll, "_openssl", original)
    assert enroll.enroll_operator(root, "operator-1", csr, server.ca_sha256, ca.ca_sha256).certificate.is_file()


def test_operator_enrollment_concurrent_duplicate_and_unsafe_locator(enrollment_store):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    root, server, ca, work = enrollment_store
    cmd = [sys.executable, "-m", "czjLLM.job_manager.central_operator_enrollment",
           str(root), "--operator-id", "operator-1", "--csr", str(work/"device.csr"),
           "--expected-server-ca-sha256", server.ca_sha256,
           "--expected-client-ca-sha256", ca.ca_sha256]
    children = [subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
    try:
        replies = []
        for child in children:
            out, err = child.communicate(timeout=90)
            replies.append((child.returncode, json.loads(out)))
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
    assert sorted(code for code, _ in replies) == [0, 3]
    assert sorted(r["status"] for _, r in replies) == ["registered", "unavailable"]
    registry = root/enroll.REGISTRY
    assert sorted(p.name for p in registry.iterdir()) == ["operator-1"]
    assert sorted(p.name for p in (registry/"operator-1").iterdir()) == ["certificate.pem", "registration.json"]
    (registry/"operator-2").symlink_to(work, target_is_directory=True)
    with pytest.raises(pki.PKIUnavailable):
        enroll.enroll_operator(root, "operator-2", (work/"device.csr").read_bytes(),
                               server.ca_sha256, ca.ca_sha256)
    assert (registry/"operator-2").is_symlink()
    (work/"link.csr").symlink_to(work/"device.csr")
    with pytest.raises(OSError):
        enroll._read_csr(work/"link.csr")


def test_operator_management_revoke_exact_leaf(enrollment_store):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_operator_management as manage
    root, server, ca, work = enrollment_store
    result = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                                    server.ca_sha256, ca.ca_sha256)
    args = (root, "operator-1", server.ca_sha256, ca.ca_sha256)
    saved = {p.name:p.read_bytes() for p in result.directory.iterdir()}
    assert manage.manage_operator(*args).status == "valid"
    with pytest.raises(pki.PKIUnavailable):
        manage.manage_operator(*args, revoke_sha256="0"*64)
    assert not (result.directory/manage.REVOKED).exists()
    revoked = manage.manage_operator(*args, revoke_sha256=result.certificate_sha256)
    assert revoked.status == "revoked"
    marker = result.directory/manage.REVOKED
    raw = marker.read_bytes()
    assert manage.manage_operator(*args) == revoked
    assert manage.manage_operator(*args, revoke_sha256=result.certificate_sha256) == revoked
    assert marker.read_bytes() == raw and marker.stat().st_mode & 0o077 == 0
    assert all((result.directory/name).read_bytes() == value for name, value in saved.items())
    # Registry revocation is not yet enforced by TLS.
    pki._openssl(shutil.which("openssl"), result.directory, "verify", "-x509_strict",
                 "-purpose", "sslclient", "-trusted", str(ca.ca), "certificate.pem")
    marker.write_bytes(b"{}")
    with pytest.raises(pki.PKIUnavailable):
        manage.manage_operator(*args)
    assert marker.read_bytes() == b"{}"


def test_operator_management_corrupt_records_and_failure(enrollment_store, monkeypatch):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_operator_management as manage
    root, server, ca, work = enrollment_store
    result = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                                    server.ca_sha256, ca.ca_sha256)
    args = (root, "operator-1", server.ca_sha256, ca.ca_sha256)
    metadata = result.directory/"registration.json"
    saved = metadata.read_bytes()
    data = json.loads(saved)
    for field, value in (("serial", "0"*32), ("certificate_sha256", "0"*64),
                         ("operator_id", "other"), ("not_after", "invalid")):
        metadata.write_bytes(manage._json_bytes(dict(data, **{field:value})))
        with pytest.raises(pki.PKIUnavailable):
            manage.manage_operator(*args)
    metadata.write_bytes(saved)
    original = result.certificate.read_bytes()
    result.certificate.write_bytes(original+original)
    with pytest.raises(pki.PKIUnavailable):
        manage.manage_operator(*args)
    result.certificate.write_bytes(original)
    marker = result.directory/manage.REVOKED
    marker.symlink_to(metadata)
    with pytest.raises(pki.PKIUnavailable):
        manage.manage_operator(*args)
    assert marker.is_symlink()
    marker.unlink()
    def fail(*args):
        raise OSError("injected write failure")
    with monkeypatch.context() as m:
        m.setattr(manage, "_write", fail)
        with pytest.raises(pki.PKIUnavailable):
            manage.manage_operator(*args, revoke_sha256=result.certificate_sha256)
    assert not marker.exists() and not list(root.glob(".revoke-stage-*"))
    assert manage.manage_operator(*args).status == "valid"
    # Only the status clock is varied; the signature and real cert are verified.
    with monkeypatch.context() as m:
        m.setattr(manage.time, "time", lambda: ssl.cert_time_to_seconds(data["not_after"])+1)
        assert manage.manage_operator(*args).status == "expired"
        m.setattr(manage.time, "time", lambda: 0)
        assert manage.manage_operator(*args).status == "not_yet_valid"


def test_operator_management_concurrent_revocation(enrollment_store):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    root, server, ca, work = enrollment_store
    result = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                                    server.ca_sha256, ca.ca_sha256)
    cmd = [sys.executable, "-m", "czjLLM.job_manager.central_operator_management",
           str(root), "--operator-id", "operator-1",
           "--expected-server-ca-sha256", server.ca_sha256,
           "--expected-client-ca-sha256", ca.ca_sha256,
           "--revoke-sha256", result.certificate_sha256]
    children = [subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
    try:
        replies = []
        for child in children:
            out, err = child.communicate(timeout=90)
            assert child.returncode == 0, err.decode(errors="replace")
            replies.append(json.loads(out))
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
    assert replies[0] == replies[1]
    assert replies[0]["status"] == "revoked"
    assert replies[0]["tls_revocation_enforced"] is False
    assert sorted(p.name for p in result.directory.iterdir()) == [
        "certificate.pem", "registration.json", "revocation.json"]


def _new_operator_csr(work, name):
    pki._openssl(shutil.which("openssl"), work, "req", "-new", "-newkey", "rsa:2048",
                 "-nodes", "-subj", "/CN=Ignored", "-keyout", name+".key", "-out", name+".csr")
    return (work/(name+".csr")).read_bytes()


def test_operator_renewal_preserves_history_and_revocation(enrollment_store):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_operator_management as manage
    from czjLLM.job_manager import central_operator_renewal as renew
    root, server, ca, work = enrollment_store
    old_csr = (work/"device.csr").read_bytes()
    args = (root, "operator-1", server.ca_sha256, ca.ca_sha256)
    first = enroll.enroll_operator(root, "operator-1", old_csr, server.ca_sha256, ca.ca_sha256)
    saved = {p.name:p.read_bytes() for p in first.directory.iterdir()}
    new_csr = _new_operator_csr(work, "next")
    def rotate(csr, pin):
        return renew.renew_operator(root, "operator-1", csr, server.ca_sha256, ca.ca_sha256, pin)
    for csr, pin in ((new_csr, "0"*64), (old_csr, first.certificate_sha256)):
        with pytest.raises(pki.PKIUnavailable):
            rotate(csr, pin)
    assert not (first.directory/manage.SUCCESSOR).exists()
    second = rotate(new_csr, first.certificate_sha256)
    assert second.directory == first.directory/manage.SUCCESSOR
    assert all((first.directory/name).read_bytes() == data for name, data in saved.items())
    history = renew.operator_history(*args)
    assert [x.status for x in history] == ["superseded", "valid"]
    assert [x.certificate_sha256 for x in history] == [first.certificate_sha256, second.certificate_sha256]
    assert manage.manage_operator(*args).certificate_sha256 == second.certificate_sha256
    with pytest.raises(pki.PKIUnavailable):
        rotate(new_csr, first.certificate_sha256)
    with pytest.raises(pki.PKIUnavailable):
        manage.manage_operator(*args, revoke_sha256=first.certificate_sha256)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_cert_chain(str(second.certificate), str(work/"next.key"))
    assert manage.manage_operator(*args, revoke_sha256=second.certificate_sha256).status == "revoked"
    third_csr = _new_operator_csr(work, "third")
    with pytest.raises(pki.PKIUnavailable):
        rotate(third_csr, second.certificate_sha256)
    assert not (second.directory/manage.SUCCESSOR).exists()
    assert [x.status for x in renew.operator_history(*args)] == ["superseded", "revoked"]
    # Superseded/revoked are registry state, not yet enforced by TLS.
    pki._openssl(shutil.which("openssl"), first.directory, "verify", "-x509_strict",
                 "-purpose", "sslclient", "-trusted", str(ca.ca), "certificate.pem")


def test_operator_renewal_failure_and_invalid_chain(enrollment_store, monkeypatch):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_operator_management as manage
    from czjLLM.job_manager import central_operator_renewal as renew
    root, server, ca, work = enrollment_store
    first = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                                   server.ca_sha256, ca.ca_sha256)
    new_csr = _new_operator_csr(work, "next")
    args = (root, "operator-1", server.ca_sha256, ca.ca_sha256)
    def rotate():
        return renew.renew_operator(root, "operator-1", new_csr, server.ca_sha256, ca.ca_sha256,
                                    first.certificate_sha256)
    def fail(*args):
        raise OSError("injected predecessor write failure")
    with monkeypatch.context() as m:
        m.setattr(renew, "_write", fail)
        with pytest.raises(pki.PKIUnavailable):
            rotate()
    assert not (first.directory/manage.SUCCESSOR).exists()
    assert not list(root.glob(".operator-renew-*"))
    assert manage.manage_operator(*args).status == "valid"
    target = first.directory/manage.SUCCESSOR
    target.symlink_to(work, target_is_directory=True)
    with pytest.raises(pki.PKIUnavailable):
        rotate()
    with pytest.raises(pki.PKIUnavailable):
        manage.manage_operator(*args)
    assert target.is_symlink()
    target.unlink()
    second = rotate()
    link = second.directory/manage.PREDECESSOR
    saved = link.read_bytes()
    link.write_bytes(b"{}")
    with pytest.raises(pki.PKIUnavailable):
        renew.operator_history(*args)
    with pytest.raises(pki.PKIUnavailable):
        manage.manage_operator(*args)
    link.write_bytes(saved)
    with monkeypatch.context() as m:
        m.setattr(manage, "MAX_GENERATIONS", 1)
        with pytest.raises(pki.PKIUnavailable):
            manage.manage_operator(*args)
    assert manage.manage_operator(*args).certificate_sha256 == second.certificate_sha256


def test_operator_concurrent_renewal_exact_leaf(enrollment_store):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_operator_renewal as renew
    root, server, ca, work = enrollment_store
    first = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                                   server.ca_sha256, ca.ca_sha256)
    _new_operator_csr(work, "next")
    cmd = [sys.executable, "-m", "czjLLM.job_manager.central_operator_renewal",
           str(root), "--operator-id", "operator-1", "--csr", str(work/"next.csr"),
           "--expected-server-ca-sha256", server.ca_sha256,
           "--expected-client-ca-sha256", ca.ca_sha256,
           "--expected-leaf-sha256", first.certificate_sha256]
    children = [subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
    try:
        replies = []
        for child in children:
            out, err = child.communicate(timeout=90)
            replies.append((child.returncode, json.loads(out)))
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
    assert sorted(code for code, _ in replies) == [0, 3]
    history = renew.operator_history(root, "operator-1", server.ca_sha256, ca.ca_sha256)
    assert len(history) == 2 and history[0].status == "superseded"


def test_operator_registry_dashboard_real_tls_admission(enrollment_store):
    import http.client
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_operator_management as manage
    from czjLLM.job_manager import central_operator_renewal as renew
    from czjLLM.job_manager.central_operator_gate import OperatorRegistryTLS
    from czjLLM.job_manager.central_dashboard import DashboardServer
    root, server, ca, work = enrollment_store
    first = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                                   server.ca_sha256, ca.ca_sha256)
    registry = OperatorRegistryTLS(str(root), "127.0.0.1", server.ca_sha256, ca.ca_sha256)
    calls = []
    def snapshot():
        calls.append(1)
        return {"schema": 1, "scope": "test", "runs": []}
    def context(cert, key):
        ctx = ssl.create_default_context(cafile=str(server.ca))
        ctx.load_cert_chain(str(cert), str(key))
        return ctx
    old_context = context(first.certificate, work/"device.key")
    with DashboardServer(str(root), 0, snapshot_provider=snapshot, operator_registry=registry) as dash:
        dash.start_managed()
        try:
            def request(ctx, path="/api/runs", bearer=True):
                conn = http.client.HTTPSConnection("127.0.0.1", dash.server_port, context=ctx, timeout=60)
                try:
                    headers = {"Authorization": "Bearer "+dash.access} if bearer else {}
                    conn.request("GET", path, headers=headers)
                    response = conn.getresponse()
                    status, body = response.status, response.read()
                    return status, body
                finally:
                    conn.close()
            assert request(old_context, "/", False)[0] == 200
            assert request(old_context, bearer=False)[0] == 401
            assert not calls
            assert request(old_context)[0] == 200
            assert len(calls) == 1
            # A CA-signed leaf with the same CN but no registry generation
            # must fail even with the valid bearer.
            csr = _new_operator_csr(work, "unregistered")
            stage = work/"unregistered-stage"
            stage.mkdir(mode=0o700)
            payload, _, _ = enroll._issue_record(shutil.which("openssl"), stage,
                server.directory, ca.directory, server.ca_sha256, ca.ca_sha256, "operator-1", csr)
            unknown = context(payload/"certificate.pem", work/"unregistered.key")
            assert request(unknown)[0] == 403
            assert request(unknown, "/", False)[0] == 403
            second = renew.renew_operator(root, "operator-1", _new_operator_csr(work, "next"),
                server.ca_sha256, ca.ca_sha256, first.certificate_sha256)
            current = context(second.certificate, work/"next.key")
            assert request(old_context)[0] == 403
            assert request(current)[0] == 200
            assert manage.manage_operator(root, "operator-1", server.ca_sha256, ca.ca_sha256,
                                          revoke_sha256=second.certificate_sha256).status == "revoked"
            # Same client TLS context, new request, no cached authorization.
            assert request(current)[0] == 403
            assert request(current, "/", False)[0] == 403
            assert request(old_context)[0] == 403
        finally:
            dash.close_managed()


def test_operator_registry_dashboard_fails_closed(enrollment_store):
    import http.client
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager.central_operator_gate import OperatorRegistryTLS
    from czjLLM.job_manager.central_dashboard import DashboardServer
    from czjLLM.job_manager.web_monitor_tls import MonitorTLS
    root, server, ca, work = enrollment_store
    first = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                                   server.ca_sha256, ca.ca_sha256)
    bad = OperatorRegistryTLS(str(root), "127.0.0.1", "0"*64, ca.ca_sha256)
    with pytest.raises(pki.PKIUnavailable):
        DashboardServer(str(root), 0, operator_registry=bad)
    gate = OperatorRegistryTLS(str(root), "127.0.0.1", server.ca_sha256, ca.ca_sha256)
    manual = MonitorTLS("127.0.0.1", str(server.cert), str(server.key), str(ca.ca))
    with pytest.raises(ValueError):
        DashboardServer(str(root), 0, tls=manual, operator_registry=gate)
    assert gate.allows(object()) is False
    ctx = ssl.create_default_context(cafile=str(server.ca))
    ctx.load_cert_chain(str(first.certificate), str(work/"device.key"))
    with DashboardServer(str(root), 0, operator_registry=gate) as dash:
        dash.start_managed()
        try:
            metadata = first.directory/"registration.json"
            saved = metadata.read_bytes()
            metadata.write_bytes(b"{}")
            conn = http.client.HTTPSConnection("127.0.0.1", dash.server_port, context=ctx, timeout=60)
            try:
                conn.request("GET", "/")
                response = conn.getresponse()
                assert response.status == 403
                response.read()
            finally:
                conn.close()
                metadata.write_bytes(saved)
        finally:
            dash.close_managed()


def _registry_service_command(runtime, root, server_pin, client_pin, port=0):
    return [sys.executable, "-m", "czjLLM.job_manager.central_service", str(runtime),
            "--idle-timeout", "60", "--dashboard-port", str(port),
            "--operator-pki-dir", str(root), "--operator-host", "127.0.0.1",
            "--expected-server-ca-sha256", server_pin,
            "--expected-client-ca-sha256", client_pin]


def test_managed_registry_https_real_service(enrollment_store):
    import http.client
    import tempfile
    import time
    from urllib.parse import urlsplit
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_operator_management as manage
    from czjLLM.job_manager import central_service as service
    from czjLLM.job_manager.central_run_registry import RunObservation
    root, server, ca, work = enrollment_store
    operator = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                                    server.ca_sha256, ca.ca_sha256)
    ctx = ssl.create_default_context(cafile=str(server.ca))
    ctx.load_cert_chain(str(operator.certificate), str(work/"device.key"))
    with tempfile.TemporaryDirectory(prefix="glm-registry-daemon-") as private:
        runtime = Path(private)/"run"
        child = subprocess.Popen(_registry_service_command(runtime, root, server.ca_sha256, ca.ca_sha256),
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic()+30
            link = None
            while time.monotonic() < deadline and child.poll() is None:
                link = service.query_dashboard_link(runtime)
                if link:
                    break
                time.sleep(0.1)
            assert link is not None and service.probe_service(runtime)
            url = urlsplit(link)
            assert url.scheme == "https" and url.hostname == "127.0.0.1"
            run_id, generation = "a"*32, "b"*32
            assert service.publish_service(runtime, run_id, generation,
                RunObservation(1, 8, 4, 2), register=True) == "accepted"
            def get(path, token=True):
                conn = http.client.HTTPSConnection(url.hostname, url.port, context=ctx, timeout=60)
                try:
                    headers = {"Authorization": "Bearer "+url.fragment} if token else {}
                    conn.request("GET", path, headers=headers)
                    response = conn.getresponse()
                    return response.status, response.read()
                finally:
                    conn.close()
            assert get("/api/runs", False)[0] == 401
            status, body = get("/api/runs")
            assert status == 200 and json.loads(body)["runs"][0]["run_id"] == run_id
            assert get("/dashboard.js", False)[0] == 200
            plain = http.client.HTTPConnection(url.hostname, url.port, timeout=3)
            try:
                with pytest.raises((OSError, http.client.HTTPException)):
                    plain.request("GET", "/")
                    plain.getresponse()
            finally:
                plain.close()
            assert manage.manage_operator(root, "operator-1", server.ca_sha256, ca.ca_sha256,
                revoke_sha256=operator.certificate_sha256).status == "revoked"
            assert get("/api/runs")[0] == 403
            assert get("/", False)[0] == 403
            assert service.publish_service(runtime, run_id, generation,
                RunObservation(2, 8, 5, 3)) == "accepted"
            assert service.query_service_snapshot(runtime)["runs"][0]["run_id"] == run_id
        finally:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)


def test_managed_registry_https_startup_refuses_failure(enrollment_store):
    import socket
    import tempfile
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_service as service
    from czjLLM.job_manager.central_operator_gate import OperatorRegistryTLS
    root, server, ca, work = enrollment_store
    enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                          server.ca_sha256, ca.ca_sha256)
    gate = OperatorRegistryTLS(str(root), "127.0.0.1", server.ca_sha256, ca.ca_sha256)
    with pytest.raises(ValueError):
        service.run_service(root, dashboard_port=0, operator_registry=gate)
    with tempfile.TemporaryDirectory(prefix="glm-registry-failure-") as private:
        runtime = Path(private)/"run"
        def check(cmd):
            result = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, timeout=60)
            assert result.returncode == 3
            assert not service.probe_service(runtime)
            assert service.query_dashboard_link(runtime) is None
            assert not (runtime/service.SOCKET_NAME).exists()
        check(_registry_service_command(runtime, root, "0"*64, ca.ca_sha256))
        with socket.socket() as occupied:
            occupied.bind(("127.0.0.1", 0))
            occupied.listen(1)
            check(_registry_service_command(runtime, root, server.ca_sha256, ca.ca_sha256,
                                            occupied.getsockname()[1]))


def test_managed_dashboard_link_private_transport_contract():
    import secrets
    from czjLLM.job_manager.central_service import _decode_dashboard_link
    fragment = secrets.token_urlsafe(32)
    for origin in ("http://127.0.0.1:9010", "https://127.0.0.1:9010",
                   "https://10.1.2.3", "https://192.168.1.2:65535"):
        value = origin+"/#"+fragment
        assert _decode_dashboard_link(value.encode("ascii")) == value
    for origin in ("http://192.168.1.2:9010", "https://8.8.8.8:9010",
                   "https://0.0.0.0:9010", "https://127.0.0.1:65536",
                   "https://127.0.0.1:0", "https://localhost:9010",
                   "https://127.0.0.1:9010@10.0.0.1", "https://127.0.0.1:9010?x=1"):
        assert _decode_dashboard_link((origin+"/#"+fragment).encode("ascii")) is None


def test_managed_registry_env_explicit_and_conflicting(enrollment_store):
    from czjLLM.job_manager.central_managed_config import registry_from_environment, registry_config_digest
    root, server, ca, _ = enrollment_store
    env = {"GLM_WEB_REMOTE": "mtls", "GLM_WEB_HOST": "127.0.0.1", "GLM_WEB_PORT": "9010",
           "GLM_CENTRAL_OPERATOR_PKI_DIR": str(root),
           "GLM_CENTRAL_SERVER_CA_SHA256": server.ca_sha256,
           "GLM_CENTRAL_CLIENT_CA_SHA256": ca.ca_sha256}
    gate, port = registry_from_environment(env)
    assert port == 9010
    assert registry_config_digest(gate, port) != registry_config_digest(gate, 9011)
    assert registry_from_environment({}) is None
    assert registry_from_environment({"GLM_WEB_REMOTE": "mtls"}) is None
    for key in ("GLM_CENTRAL_OPERATOR_PKI_DIR", "GLM_CENTRAL_SERVER_CA_SHA256",
                "GLM_CENTRAL_CLIENT_CA_SHA256"):
        incomplete = dict(env)
        incomplete.pop(key)
        with pytest.raises(ValueError):
            registry_from_environment(incomplete)
    for updates in ({"GLM_WEB_REMOTE": "off"}, {"GLM_WEB_PORT": "0"},
                    {"GLM_WEB_PORT": "65536"}, {"GLM_WEB_TLS_KEY": "/manual/key"}):
        with pytest.raises(ValueError):
            registry_from_environment(dict(env, **updates))


def test_managed_registry_existing_daemon_mode_matching(enrollment_store):
    import tempfile
    import time
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager.central_operator_gate import OperatorRegistryTLS
    from czjLLM.job_manager.central_managed_config import registry_config_digest
    from czjLLM.job_manager import central_service as service
    from czjLLM.job_manager.central_service_client import ensure_service, publish_reconnecting
    from czjLLM.job_manager.central_run_registry import RunObservation
    root, server, ca, work = enrollment_store
    enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                          server.ca_sha256, ca.ca_sha256)
    gate = OperatorRegistryTLS(str(root), "127.0.0.1", server.ca_sha256, ca.ca_sha256)
    wrong = OperatorRegistryTLS(str(root), "127.0.0.1", "0"*64, ca.ca_sha256)
    with tempfile.TemporaryDirectory(prefix="glm-config-") as private:
        for mode in ("legacy", "registry"):
            runtime = Path(private)/mode
            cmd = (_registry_service_command(runtime, root, server.ca_sha256, ca.ca_sha256)
                   if mode == "registry" else [sys.executable, "-m",
                       "czjLLM.job_manager.central_service", str(runtime),
                       "--idle-timeout", "60", "--dashboard-port", "0"])
            child = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
            try:
                deadline = time.monotonic()+30
                while not service.probe_service(runtime) and time.monotonic()<deadline:
                    time.sleep(0.1)
                assert service.probe_service(runtime)
                expected = mode == "registry"
                assert ensure_service(runtime, dashboard_port=0, operator_registry=gate) is expected
                assert service.query_registry_config(runtime) == (
                    registry_config_digest(gate, 0) if expected else None)
                assert not ensure_service(runtime, dashboard_port=0, operator_registry=wrong)
                assert not ensure_service(runtime, dashboard_port=9011, operator_registry=gate)
                assert publish_reconnecting(runtime, "a"*32, "b"*32, RunObservation(1, 8, 4, 2),
                                            dashboard_port=0, operator_registry=wrong) is None
                assert not service.query_service_snapshot(runtime)["runs"]
                assert child.poll() is None
            finally:
                if child.poll() is None:
                    child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)


def test_managed_registry_autostart_exact_config(enrollment_store):
    import tempfile
    import time
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager.central_operator_gate import OperatorRegistryTLS
    from czjLLM.job_manager.central_service_client import ensure_service
    from czjLLM.job_manager.central_service import probe_service, query_dashboard_link
    root, server, ca, work = enrollment_store
    enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                          server.ca_sha256, ca.ca_sha256)
    gate = OperatorRegistryTLS(str(root), "127.0.0.1", server.ca_sha256, ca.ca_sha256)
    with tempfile.TemporaryDirectory(prefix="glm-auto-config-") as private:
        runtime = Path(private)/"run"
        try:
            assert ensure_service(runtime, idle_timeout=4, startup_timeout=10,
                                  dashboard_port=0, operator_registry=gate)
            assert query_dashboard_link(runtime).startswith("https://")
        finally:
            deadline = time.monotonic()+20
            while probe_service(runtime) and time.monotonic()<deadline:
                time.sleep(0.1)
            assert not probe_service(runtime)


@pytest.mark.parametrize("during_launch", [False, True])
@pytest.mark.parametrize("matching", [False, True])
def test_registry_config_rechecked_after_ping(monkeypatch, tmp_path, during_launch, matching):
    from czjLLM.job_manager import central_service_client as client
    from czjLLM.job_manager.central_operator_gate import OperatorRegistryTLS
    from czjLLM.job_manager.central_managed_config import registry_config_digest
    gate = OperatorRegistryTLS(str(tmp_path/"pki"), "127.0.0.1", "a"*64, "b"*64)
    expected = registry_config_digest(gate, 9010)
    values = ([None, None] if during_launch else [None]) + [
        expected if matching else "0"*64]
    pings = iter([False, True] if during_launch else [True])
    monkeypatch.setattr(client, "query_registry_config", lambda _: values.pop(0))
    monkeypatch.setattr(client, "probe_service", lambda _: next(pings))
    launches = []
    class Child:
        def wait(self):
            return 0
    def spawn(*args, **kwargs):
        launches.append(1)
        return Child()
    monkeypatch.setattr(client.subprocess, "Popen", spawn)
    assert client.ensure_service(tmp_path/"run", dashboard_port=9010,
                                 operator_registry=gate) is matching
    assert not values
    assert len(launches) == int(during_launch)


def test_server_maintenance_threshold_and_preserved_keys(tmp_path, monkeypatch):
    root = tmp_path/"pki"
    identity = pki.ensure_server_identity(root, "127.0.0.1")
    original = _bytes(identity.directory)
    args = (root, "127.0.0.1", identity.ca_sha256)
    current = pki.maintain_server_identity(*args)
    assert current.status == "unchanged"
    assert _bytes(identity.directory) == original
    for days in (0, 91, True):
        with pytest.raises(pki.PKIUnavailable):
            pki.maintain_server_identity(*args, renewal_days=days)
    with pytest.raises(pki.PKIUnavailable):
        pki.maintain_server_identity(root, "127.0.0.1", "0"*64)
    assert _bytes(identity.directory) == original
    # Issue a real short-lived leaf via the existing pinned renewal path.
    with monkeypatch.context() as m:
        m.setattr(pki, "SERVER_DAYS", 7)
        pki.renew_server_identity(*args)
    short = _bytes(identity.directory)
    result = pki.maintain_server_identity(*args)
    assert result.status == "renewed"
    final = _bytes(identity.directory)
    assert final["server.pem"] != short["server.pem"]
    assert all(final[name] == original[name] for name in ("ca.pem","ca.key","server.key"))
    assert pki.maintain_server_identity(*args).status == "unchanged"
    assert _bytes(identity.directory) == final


def test_server_maintenance_corrupt_missing_and_unsafe_leaf(tmp_path):
    root = tmp_path/"pki"
    identity = pki.ensure_server_identity(root, "127.0.0.1")
    args = (root, "127.0.0.1", identity.ca_sha256)
    leaf = identity.cert
    original = leaf.read_bytes()
    for raw in (b"", b"corrupt", original+original):
        leaf.write_bytes(raw)
        with pytest.raises(pki.PKIUnavailable):
            pki.maintain_server_identity(*args)
        assert leaf.read_bytes() == raw
    leaf.unlink()
    with pytest.raises(pki.PKIUnavailable):
        pki.maintain_server_identity(*args)
    assert not leaf.exists()
    leaf.symlink_to(identity.ca)
    with pytest.raises(pki.PKIUnavailable):
        pki.maintain_server_identity(*args)
    assert leaf.is_symlink()


def test_server_maintenance_concurrent_ticks(tmp_path, monkeypatch):
    root = tmp_path/"pki"
    identity = pki.ensure_server_identity(root, "127.0.0.1")
    with monkeypatch.context() as m:
        m.setattr(pki, "SERVER_DAYS", 7)
        pki.renew_server_identity(root, "127.0.0.1", identity.ca_sha256)
    cmd = [sys.executable, "-m", "czjLLM.job_manager.central_pki", str(root),
           "--host", "127.0.0.1", "--maintain-days", "30",
           "--expected-ca-sha256", identity.ca_sha256]
    children = [subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
    try:
        replies = []
        for child in children:
            out, err = child.communicate(timeout=90)
            assert child.returncode == 0, err.decode(errors="replace")
            replies.append(json.loads(out))
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
    assert sorted(x["status"] for x in replies) == ["renewed","unchanged"]
    assert len({x["certificate_sha256"] for x in replies}) == 1
    assert all(x["listener_reloaded"] is False for x in replies)


def _tls_peer_hash(dashboard, context):
    import socket
    with socket.create_connection(("127.0.0.1", dashboard.server_port), timeout=10) as raw:
        with context.wrap_socket(raw, server_hostname="127.0.0.1") as conn:
            pin = hashlib.sha256(conn.getpeercert(binary_form=True)).hexdigest()
            request = ("GET / HTTP/1.1\r\nHost: 127.0.0.1:"+str(dashboard.server_port)
                       +"\r\nConnection: close\r\n\r\n")
            conn.sendall(request.encode("ascii"))
            assert conn.recv(4096).startswith(b"HTTP/1.0 200")
            return pin


def test_registry_context_refresh_real_tls_and_failure(enrollment_store):
    import socket
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager.central_operator_gate import OperatorRegistryTLS
    from czjLLM.job_manager.central_dashboard import DashboardServer
    root, server, ca, work = enrollment_store
    operator = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                                    server.ca_sha256, ca.ca_sha256)
    gate = OperatorRegistryTLS(str(root), "127.0.0.1", server.ca_sha256, ca.ca_sha256)
    ctx = ssl.create_default_context(cafile=str(server.ca))
    ctx.load_cert_chain(str(operator.certificate), str(work/"device.key"))
    with DashboardServer(str(root), 0, operator_registry=gate) as dashboard:
        dashboard.start_managed()
        try:
            url = dashboard.operator_url
            original = _tls_peer_hash(dashboard, ctx)
            initial_context = dashboard._tls_context
            assert dashboard.refresh_registry_tls()
            assert dashboard._tls_context is initial_context
            pki.renew_server_identity(root, "127.0.0.1", server.ca_sha256)
            assert dashboard.refresh_registry_tls()
            assert dashboard._tls_context is not initial_context
            updated = _tls_peer_hash(dashboard, ctx)
            assert updated != original
            assert dashboard.available_operator_url == url
            leaf = server.cert.read_bytes()
            server.cert.write_bytes(b"corrupt")
            assert not dashboard.refresh_registry_tls()
            assert dashboard.available_operator_url is None
            with socket.create_connection(("127.0.0.1", dashboard.server_port), timeout=5) as raw:
                with pytest.raises(OSError):
                    ctx.wrap_socket(raw, server_hostname="127.0.0.1")
            server.cert.write_bytes(leaf)
            assert dashboard.refresh_registry_tls()
            assert dashboard.available_operator_url == url
            assert _tls_peer_hash(dashboard, ctx) == updated
        finally:
            dashboard.close_managed()
        assert not dashboard.refresh_registry_tls()


def test_registry_managed_maintenance_timer_preserves_registry(enrollment_store, monkeypatch):
    import http.client
    import tempfile
    import time
    from urllib.parse import urlsplit
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_service as service
    from czjLLM.job_manager.central_run_registry import RunObservation
    root, server, ca, work = enrollment_store
    operator = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                                    server.ca_sha256, ca.ca_sha256)
    with monkeypatch.context() as m:
        m.setattr(pki, "SERVER_DAYS", 7)
        pki.renew_server_identity(root, "127.0.0.1", server.ca_sha256)
    short = server.cert.read_bytes()
    ctx = ssl.create_default_context(cafile=str(server.ca))
    ctx.load_cert_chain(str(operator.certificate), str(work/"device.key"))
    with tempfile.TemporaryDirectory(prefix="glm-tls-tick-") as private:
        runtime = Path(private)/"run"
        cmd = _registry_service_command(runtime, root, server.ca_sha256, ca.ca_sha256)
        cmd += ["--maintenance-days", "30", "--maintenance-interval", "1"]
        child = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic()+30
            link = None
            while time.monotonic()<deadline and child.poll() is None:
                link = service.query_dashboard_link(runtime)
                if link:
                    break
                time.sleep(0.1)
            assert link and link.startswith("https://")
            rid, generation = "a"*32, "b"*32
            assert service.publish_service(runtime, rid, generation,
                                           RunObservation(1, 8, 4, 2), register=True) == "accepted"
            url = urlsplit(link)
            def peer():
                conn = http.client.HTTPSConnection(url.hostname, url.port, context=ctx, timeout=10)
                try:
                    conn.connect()
                    observed = hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest()
                    conn.request("GET", "/api/runs", headers={"Authorization": "Bearer "+url.fragment})
                    response = conn.getresponse()
                    assert response.status == 200
                    assert json.loads(response.read())["runs"][0]["run_id"] == rid
                    return observed
                finally:
                    conn.close()
            deadline = time.monotonic()+40
            observed = None
            while time.monotonic()<deadline:
                if server.cert.read_bytes() != short:
                    expected = hashlib.sha256(ssl.PEM_cert_to_DER_cert(server.cert.read_text())).hexdigest()
                    observed = peer()
                    if observed == expected:
                        break
                time.sleep(0.2)
            assert observed is not None and observed == expected
            assert service.query_dashboard_link(runtime) == link
            assert service.publish_service(runtime, rid, generation,
                                           RunObservation(2, 8, 5, 3)) == "accepted"
            assert child.poll() is None
        finally:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)


def test_managed_tls_maintenance_requires_explicit_registry(tmp_path):
    from czjLLM.job_manager.central_dashboard import DashboardServer
    from czjLLM.job_manager.central_service import run_service
    with pytest.raises(ValueError):
        DashboardServer(str(tmp_path), 0, maintenance_days=30)
    with pytest.raises(ValueError):
        run_service(tmp_path/"run", dashboard_port=0, maintenance_days=30)


@pytest.mark.parametrize("generation_limit", [4, 16], ids=["baseline", "capacity"])
def test_registry_authorization_measured_generations_and_ipc(enrollment_store, generation_limit):
    """Real service/TLS/PKI baseline; no performance threshold or cache."""
    import http.client
    import queue
    import statistics
    import tempfile
    import threading
    import time
    from urllib.parse import urlsplit
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_operator_management as manage
    from czjLLM.job_manager import central_operator_renewal as renew
    from czjLLM.job_manager import central_service as service
    from czjLLM.job_manager.central_run_registry import RunObservation
    root, server, ca, work = enrollment_store
    operator = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                                    server.ca_sha256, ca.ca_sha256)
    old = operator
    def context(cert, key):
        ctx = ssl.create_default_context(cafile=str(server.ca))
        ctx.load_cert_chain(str(cert), str(key))
        return ctx
    first_ctx = context(old.certificate, work/"device.key")
    def summary(samples):
        values = sorted(samples)
        return {"count": len(values), "min": values[0],
                "median": statistics.median(values), "max": values[-1]}
    with tempfile.TemporaryDirectory(prefix="glm-registry-measure-") as private:
        runtime = Path(private)/"run"
        cmd = _registry_service_command(runtime, root, server.ca_sha256, ca.ca_sha256)
        # The fixture driver wraps real operations only; no production switch.
        cmd = [sys.executable, "-u", "-c",
               "import runpy,sys; p=sys.argv.pop(1); runpy.run_path(p,run_name='__main__')",
               str(Path(__file__).with_name("central_registry_measure_driver.py")), *cmd[3:]]
        child = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, text=True)
        events = queue.Queue()
        def collect():
            for line in child.stdout:
                events.put(line.rstrip())
        reader = threading.Thread(target=collect, daemon=True)
        reader.start()
        def event(prefix):
            line = events.get(timeout=60)
            assert line.startswith(prefix)
            return line[len(prefix):]
        try:
            deadline = time.monotonic()+30
            link = None
            while time.monotonic()<deadline and child.poll() is None:
                link = service.query_dashboard_link(runtime)
                if link:
                    break
                time.sleep(0.1)
            assert link and link.startswith("https://")
            url = urlsplit(link)
            rid, generation = "a"*32, "b"*32
            assert service.publish_service(runtime, rid, generation,
                                           RunObservation(1, 8, 4, 2), register=True) == "accepted"
            seq = 1
            def ipc():
                nonlocal seq
                seq += 1
                started = time.monotonic()
                assert service.publish_service(runtime, rid, generation,
                                               RunObservation(seq, 8, 4, 2)) == "accepted"
                return time.monotonic()-started
            baseline = [ipc() for _ in range(3)]
            def request(ctx, expected):
                start = time.monotonic()
                conn = http.client.HTTPSConnection(url.hostname, url.port, context=ctx, timeout=60)
                try:
                    conn.request("GET", "/api/runs", headers={"Authorization": "Bearer "+url.fragment})
                    response = conn.getresponse()
                    body = response.read()
                    assert response.status == expected
                    if expected == 200:
                        assert json.loads(body)["runs"][0]["run_id"] == rid
                    return time.monotonic()-start
                finally:
                    conn.close()
            def sample(ctx, expected):
                latency = request(ctx, expected)
                assert event("GATE_BEGIN") == ""
                result = json.loads(event("GATE_SAMPLE="))
                assert result["allowed"] is (expected == 200)
                assert result["openssl_calls"] > 0
                assert 0 <= result["lease_wait_seconds"] <= result["authorization_seconds"]
                result["https_seconds"] = latency
                return result
            one = [sample(first_ctx, 200) for _ in range(3)]
            for index in range(2,5):
                name = "measure-"+str(index)
                operator = renew.renew_operator(root, "operator-1", _new_operator_csr(work, name),
                    server.ca_sha256, ca.ca_sha256, operator.certificate_sha256)
            current_ctx = context(operator.certificate, work/"measure-4.key")
            four = [sample(current_ctx, 200) for _ in range(3)]
            assert min(x["openssl_calls"] for x in four) > max(x["openssl_calls"] for x in one)
            superseded = sample(first_ctx, 403)

            # Hold the real PKI lease until an HTTP request enters its gate.
            # The separate local IPC path must still accept producer updates.
            completed = queue.Queue()
            def contended_request():
                try:
                    completed.put((True, request(current_ctx, 200)))
                except Exception as exc:
                    completed.put((False, type(exc).__name__))
            with pki._acquire(root):
                worker = threading.Thread(target=contended_request, daemon=True)
                worker.start()
                assert event("GATE_BEGIN") == ""
                assert event("LEASE_CONTENDED") == ""
                during = [ipc() for _ in range(3)]
                time.sleep(0.25)
            worker.join(timeout=60)
            assert not worker.is_alive()
            ok, elapsed = completed.get(timeout=1)
            assert ok
            contended = json.loads(event("GATE_SAMPLE="))
            assert contended["allowed"] is True
            assert contended["lease_wait_seconds"] >= 0.2
            contended["https_seconds"] = elapsed
            capacity = None
            if generation_limit == 16:
                assert manage.MAX_GENERATIONS == 16
                for index in range(5, generation_limit+1):
                    ipc()
                    name = "measure-"+str(index)
                    previous_ctx = current_ctx
                    operator = renew.renew_operator(root, "operator-1", _new_operator_csr(work, name),
                        server.ca_sha256, ca.ca_sha256, operator.certificate_sha256)
                    current_ctx = context(operator.certificate, work/(name+".key"))
                sixteen = [sample(current_ctx, 200) for _ in range(3)]
                assert min(x["openssl_calls"] for x in sixteen) > max(x["openssl_calls"] for x in four)
                history = renew.operator_history(root, "operator-1", server.ca_sha256, ca.ca_sha256)
                assert len(history) == generation_limit
                assert all(item.status == "superseded" for item in history[:-1])
                assert history[-1].status == "valid"
                assert history[-1].certificate_sha256 == operator.certificate_sha256
                with pytest.raises(pki.PKIUnavailable):
                    renew.renew_operator(root, "operator-1", _new_operator_csr(work, "measure-overflow"),
                        server.ca_sha256, ca.ca_sha256, operator.certificate_sha256)
                assert renew.operator_history(root, "operator-1", server.ca_sha256, ca.ca_sha256) == history
                assert sample(current_ctx, 200)["allowed"] is True
                oldest_denied = sample(first_ctx, 403)
                predecessor_denied = sample(previous_ctx, 403)
                record = old.directory/"registration.json"
                original_record = record.read_bytes()
                try:
                    record.write_bytes(b"corrupt")
                    assert sample(current_ctx, 403)["allowed"] is False
                finally:
                    record.write_bytes(original_record)
                assert sample(current_ctx, 200)["allowed"] is True
                capacity = {"generation_limit": generation_limit, "sixteen": sixteen,
                            "oldest_denied": oldest_denied, "predecessor_denied": predecessor_denied,
                            "overflow_denied": True, "corrupt_ancestor_denied": True}
            assert manage.manage_operator(root, "operator-1", server.ca_sha256, ca.ca_sha256,
                revoke_sha256=operator.certificate_sha256).status == "revoked"
            denied = sample(current_ctx, 403)
            assert service.query_service_snapshot(runtime)["runs"][0]["run_id"] == rid
            # Report only numeric fixture measurements, not secrets or identities.
            def aggregate(rows):
                return {key: summary([row[key] for row in rows]) for key in (
                    "https_seconds", "authorization_seconds", "openssl_calls",
                    "openssl_seconds", "lease_wait_seconds", "service_cpu_seconds",
                    "reaped_child_cpu_seconds", "rss_before_kib", "rss_after_kib")}
            if capacity is None:
                print("CENTRAL_REGISTRY_AUTHORIZATION_SAMPLE="+json.dumps({
                    "schema": 1, "scope": "disposable_linux_loopback_fixture",
                    "one_generation": aggregate(one), "four_generations": aggregate(four),
                    "contended": contended, "superseded": superseded, "revoked": denied,
                    "ipc_baseline_seconds": summary(baseline),
                    "ipc_during_gate_seconds": summary(during)}, sort_keys=True))
            else:
                print("CENTRAL_REGISTRY_CAPACITY_SAMPLE="+json.dumps({
                    "schema": 1, "scope": "disposable_linux_loopback_fixture",
                    "generation_limit": capacity["generation_limit"],
                    "one_generation": aggregate(one), "four_generations": aggregate(four),
                    "sixteen_generations": aggregate(capacity["sixteen"]),
                    "oldest_denied": capacity["oldest_denied"],
                    "predecessor_denied": capacity["predecessor_denied"],
                    "overflow_denied": capacity["overflow_denied"],
                    "corrupt_ancestor_denied": capacity["corrupt_ancestor_denied"],
                    "revoked": denied, "contended_four_generations": contended,
                    "ipc_baseline_seconds": summary(baseline),
                    "ipc_during_gate_seconds": summary(during)}, sort_keys=True))
        finally:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
            reader.join(timeout=2)
            child.stdout.close()


def test_operator_deep_json_record_fails_closed(enrollment_store):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_operator_management as manage
    root, server, ca, work = enrollment_store
    operator = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                                    server.ca_sha256, ca.ca_sha256)
    path = operator.directory/"registration.json"
    original = path.read_bytes()
    path.write_bytes(b'{"x":'+b"["*10000+b"0"+b"]"*10000+b"}")
    with pytest.raises(pki.PKIUnavailable):
        manage.manage_operator(root, "operator-1", server.ca_sha256, ca.ca_sha256)
    path.write_bytes(original)
    assert manage.manage_operator(root, "operator-1", server.ca_sha256, ca.ca_sha256).status == "valid"


def test_operator_revocation_retry_resyncs_published_marker(enrollment_store, monkeypatch):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_operator_management as manage
    root, server, ca, work = enrollment_store
    operator = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                                    server.ca_sha256, ca.ca_sha256)
    args = (root, "operator-1", server.ca_sha256, ca.ca_sha256)
    original_sync = manage._sync_dir
    def failing_sync(path):
        if path == operator.directory:
            raise OSError("fixture durability barrier")
        return original_sync(path)
    with monkeypatch.context() as m:
        m.setattr(manage, "_sync_dir", failing_sync)
        with pytest.raises(pki.PKIUnavailable):
            manage.manage_operator(*args, revoke_sha256=operator.certificate_sha256)
        marker = operator.directory/manage.REVOKED
        saved = marker.read_bytes()
        assert manage.manage_operator(*args).status == "revoked"
        with pytest.raises(pki.PKIUnavailable):
            manage.manage_operator(*args, revoke_sha256=operator.certificate_sha256)
        assert marker.read_bytes() == saved
    assert manage.manage_operator(*args, revoke_sha256=operator.certificate_sha256).status == "revoked"
    assert marker.read_bytes() == saved


def test_registry_dashboard_close_during_real_lease_wait(enrollment_store, monkeypatch):
    """A blocked read-only gate must exit before the held PKI lease is released."""
    import http.client
    import queue
    import threading
    import time
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_operator_management as manage
    from czjLLM.job_manager.central_operator_gate import OperatorRegistryTLS
    from czjLLM.job_manager.central_dashboard import DashboardServer
    root, server, ca, work = enrollment_store
    operator = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                                    server.ca_sha256, ca.ca_sha256)
    gate = OperatorRegistryTLS(str(root), "127.0.0.1", server.ca_sha256, ca.ca_sha256)
    context = ssl.create_default_context(cafile=str(server.ca))
    context.load_cert_chain(str(operator.certificate), str(work/"device.key"))
    conflict = threading.Event()
    original = pki.SingletonLease.try_acquire
    def observe(cls, directory):
        result = original(directory)
        if Path(directory) == root and result is None:
            conflict.set()
        return result
    monkeypatch.setattr(pki.SingletonLease, "try_acquire", classmethod(observe))
    dashboard = DashboardServer(str(root), 0, operator_registry=gate)
    result = queue.Queue()
    def request():
        conn = http.client.HTTPSConnection("127.0.0.1", dashboard.server_port,
                                           context=context, timeout=20)
        try:
            conn.request("GET", "/")
            response = conn.getresponse()
            result.put(response.status)
        except (OSError, http.client.HTTPException):
            result.put(None)
        finally:
            conn.close()
    dashboard.start_managed()
    try:
        with pki._acquire(root):
            client = threading.Thread(target=request, daemon=True)
            client.start()
            assert conflict.wait(10)
            start = time.monotonic()
            dashboard.close_managed()
            close_elapsed = time.monotonic()-start
            assert dashboard.available_operator_url is None
            assert not dashboard.refresh_registry_tls()
            assert dashboard.socket.fileno() == -1
            dashboard._thread.join(timeout=3)
            cancelled_while_held = not dashboard._thread.is_alive()
            assert cancelled_while_held
        client.join(timeout=20)
        dashboard._thread.join(timeout=20)
        assert not client.is_alive() and not dashboard._thread.is_alive()
        assert result.get(timeout=1) is None
        assert manage.manage_operator(root, "operator-1", server.ca_sha256,
                                      ca.ca_sha256).status == "valid"
        print("CENTRAL_REGISTRY_SHUTDOWN_SAMPLE="+json.dumps({
            "schema": 1, "close_seconds": close_elapsed,
            "worker_cancelled_while_lease_held": cancelled_while_held,
            "worker_exited_after_release": True}, sort_keys=True))
    finally:
        dashboard.close_managed()


def test_pki_backup_preflight_complete_revoked_chain(enrollment_store):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_operator_management as manage
    from czjLLM.job_manager import central_operator_renewal as renew
    from czjLLM.job_manager import central_pki_backup as backup
    root, server, ca, work = enrollment_store
    operator = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                                    server.ca_sha256, ca.ca_sha256)
    operator = renew.renew_operator(root, "operator-1", _new_operator_csr(work, "backup-next"),
                server.ca_sha256, ca.ca_sha256, operator.certificate_sha256)
    manage.manage_operator(root, "operator-1", server.ca_sha256, ca.ca_sha256,
                           revoke_sha256=operator.certificate_sha256)
    args = (root, "127.0.0.1", server.ca_sha256, ca.ca_sha256)
    before = {str(p.relative_to(root)): p.read_bytes()
              for p in root.rglob("*") if p.is_file()}
    result = backup.inspect_backup_source(*args)
    assert (result.operators, result.generations, result.revoked, result.files) == (1, 2, 1, 12)
    assert result.total_bytes == sum(len(v) for k,v in before.items()
                                     if k != "central-monitor.lock")
    assert before == {str(p.relative_to(root)): p.read_bytes()
                      for p in root.rglob("*") if p.is_file()}
    with pytest.raises(pki.PKIUnavailable):
        backup.inspect_backup_source(root, "127.0.0.1", "0"*64, ca.ca_sha256)


def test_pki_backup_preflight_rejects_unknown_and_unsafe_files(enrollment_store, monkeypatch):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_pki_backup as backup
    root, server, ca, work = enrollment_store
    operator = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                                    server.ca_sha256, ca.ca_sha256)
    args = (root, "127.0.0.1", server.ca_sha256, ca.ca_sha256)
    extra = operator.directory/"unexpected"
    extra.write_bytes(b"fixture")
    with pytest.raises(pki.PKIUnavailable):
        backup.inspect_backup_source(*args)
    extra.unlink()
    stage = root/".pki-stage-fixture"
    stage.mkdir(mode=0o700)
    with pytest.raises(pki.PKIUnavailable):
        backup.inspect_backup_source(*args)
    stage.rmdir()
    cert = operator.certificate
    raw = cert.read_bytes()
    cert.unlink()
    cert.symlink_to(server.cert)
    with pytest.raises(pki.PKIUnavailable):
        backup.inspect_backup_source(*args)
    cert.unlink()
    cert.write_bytes(raw)
    cert.chmod(0o600)
    with monkeypatch.context() as m:
        m.setattr(backup, "MAX_BACKUP_BYTES", 1)
        with pytest.raises(pki.PKIUnavailable):
            backup.inspect_backup_source(*args)
    with monkeypatch.context() as m:
        m.setattr(backup, "MAX_OPERATORS", 0)
        with pytest.raises(pki.PKIUnavailable):
            backup.inspect_backup_source(*args)
    assert backup.inspect_backup_source(*args).operators == 1


def test_pki_backup_export_private_exact_and_no_clobber(enrollment_store, tmp_path):
    import stat
    import zipfile
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_pki_backup as backup
    root, server, ca, work = enrollment_store
    enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                          server.ca_sha256, ca.ca_sha256)
    private = tmp_path/"backup"
    private.mkdir(mode=0o700)
    destination = private/"identity.zip"
    args = (root, "127.0.0.1", server.ca_sha256, ca.ca_sha256)
    with pytest.raises(pki.PKIUnavailable):
        backup.export_backup(*args, destination)
    assert not destination.exists()
    result = backup.export_backup(*args, destination, confirm_private_backup=True)
    raw = destination.read_bytes()
    assert result.archive_sha256 == hashlib.sha256(raw).hexdigest()
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    assert destination.stat().st_nlink == 1
    with zipfile.ZipFile(destination) as archive:
        expected = {p.relative_to(root).as_posix():p.read_bytes()
                    for p in root.rglob("*") if p.is_file() and p.name != "central-monitor.lock"}
        assert set(archive.namelist()) == set(expected)
        assert all(archive.read(name) == value for name,value in expected.items())
        assert all(item.compress_type == zipfile.ZIP_STORED for item in archive.infolist())
    with pytest.raises(pki.PKIUnavailable):
        backup.export_backup(*args, destination, confirm_private_backup=True)
    assert destination.read_bytes() == raw
    with pytest.raises(pki.PKIUnavailable):
        backup.export_backup(*args, root/"inside.zip", confirm_private_backup=True)
    alias = private/"alias.zip"
    alias.symlink_to(destination)
    with pytest.raises(pki.PKIUnavailable):
        backup.export_backup(*args, alias, confirm_private_backup=True)
    assert alias.is_symlink() and destination.read_bytes() == raw


def test_pki_backup_export_failed_publication(enrollment_store, tmp_path, monkeypatch):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_pki_backup as backup
    root, server, ca, work = enrollment_store
    enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                          server.ca_sha256, ca.ca_sha256)
    args = (root, "127.0.0.1", server.ca_sha256, ca.ca_sha256)
    private = tmp_path/"backup"
    private.mkdir(mode=0o755)
    destination = private/"identity.zip"
    with pytest.raises(pki.PKIUnavailable):
        backup.export_backup(*args, destination, confirm_private_backup=True)
    private.chmod(0o700)
    def fail(*args, **kwargs):
        raise OSError("fixture publication failure")
    with monkeypatch.context() as m:
        m.setattr(backup.os, "link", fail)
        with pytest.raises(pki.PKIUnavailable):
            backup.export_backup(*args, destination, confirm_private_backup=True)
    assert not destination.exists()
    assert not list(private.iterdir())


def test_pki_backup_verify_restores_revoked_history_only_in_private_stage(enrollment_store, tmp_path):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_operator_management as manage
    from czjLLM.job_manager import central_operator_renewal as renew
    from czjLLM.job_manager import central_pki_backup as backup
    from czjLLM.job_manager import central_pki_backup_verify as verify
    root, server, ca, work = enrollment_store
    op = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                                server.ca_sha256, ca.ca_sha256)
    op = renew.renew_operator(root, "operator-1", _new_operator_csr(work, "verify-next"),
                              server.ca_sha256, ca.ca_sha256, op.certificate_sha256)
    manage.manage_operator(root, "operator-1", server.ca_sha256, ca.ca_sha256,
                           revoke_sha256=op.certificate_sha256)
    private = tmp_path/"offline"
    private.mkdir(mode=0o700)
    workspace = tmp_path/"verify"
    workspace.mkdir(mode=0o700)
    archive = private/"backup.zip"
    result = backup.export_backup(root, "127.0.0.1", server.ca_sha256, ca.ca_sha256,
                                  archive, confirm_private_backup=True)
    args = (archive, workspace, "127.0.0.1", server.ca_sha256, ca.ca_sha256, result.archive_sha256)
    original = archive.read_bytes()
    assert verify.verify_backup(*args, confirm_private_workspace=True) == result.inventory
    assert not list(workspace.iterdir())
    assert archive.read_bytes() == original
    assert manage.manage_operator(root, "operator-1", server.ca_sha256, ca.ca_sha256).status == "revoked"
    with pytest.raises(pki.PKIUnavailable):
        verify.verify_backup(*args[:-1], "0"*64, confirm_private_workspace=True)
    with pytest.raises(pki.PKIUnavailable):
        verify.verify_backup(archive, root, *args[2:], confirm_private_workspace=True)
    assert not list(workspace.iterdir())


@pytest.mark.parametrize("name", ["../escape", "/absolute", "operators-v1/../registration.json",
                                "identity-v1/unknown", "operators-v1/bad/other/certificate.pem"])
def test_pki_backup_verify_rejects_unsafe_entry(enrollment_store, tmp_path, name):
    import zipfile
    from czjLLM.job_manager import central_pki_backup_verify as verify
    root, server, ca, _ = enrollment_store
    private = tmp_path/"offline"
    private.mkdir(mode=0o700)
    workspace = tmp_path/"verify"
    workspace.mkdir(mode=0o700)
    archive = private/"bad.zip"
    with zipfile.ZipFile(archive, "w") as z:
        info = zipfile.ZipInfo(name)
        info.create_system = 3
        info.external_attr = 0o100600 << 16
        z.writestr(info, b"fixture")
    archive.chmod(0o600)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    with pytest.raises(pki.PKIUnavailable):
        verify.verify_backup(archive, workspace, "127.0.0.1", server.ca_sha256,
                             ca.ca_sha256, digest, confirm_private_workspace=True)
    assert not list(workspace.iterdir())
    assert not (tmp_path/"escape").exists()


def test_backup_directory_preflight_rejects_zip64_locator_and_count_override():
    import io
    import struct
    import zipfile
    from czjLLM.job_manager import central_pki_backup_verify as verify
    fp = io.BytesIO()
    with zipfile.ZipFile(fp, "w") as archive:
        for name in ("identity-v1/ca.pem", "identity-v1/server.pem"):
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100600 << 16
            archive.writestr(info, b"fixture")
    raw = fp.getvalue()
    assert verify._archive_count(io.BytesIO(raw), len(raw)) == 2
    wrong = bytearray(raw)
    # Classic EOCD says one record but actually contains two.
    struct.pack_into("<HH", wrong, len(wrong)-14, 1, 1)
    with pytest.raises(pki.PKIUnavailable):
        verify._archive_count(io.BytesIO(wrong), len(wrong))
    # A ZIP64 locator immediately before EOCD must be rejected independently
    # of otherwise plausible classic bounds.
    fields = list(verify.EOCD.unpack(raw[-verify.EOCD.size:]))
    fields[5] += 20
    locator = struct.pack("<4sLQL", b"PK\x06\x07", 0, 0, 1)
    forged = raw[:-verify.EOCD.size] + locator + verify.EOCD.pack(*fields)
    with pytest.raises(pki.PKIUnavailable):
        verify._archive_count(io.BytesIO(forged), len(forged))


def test_pki_acquire_cancel_after_real_lock_acquisition(tmp_path, monkeypatch):
    import threading
    root = tmp_path/"pki"
    root.mkdir(mode=0o700)
    stopped = threading.Event()
    original = pki.SingletonLease.try_acquire
    def acquire_and_cancel(cls, directory):
        lease = original(directory)
        assert lease is not None
        stopped.set()
        return lease
    with monkeypatch.context() as m:
        m.setattr(pki.SingletonLease, "try_acquire", classmethod(acquire_and_cancel))
        with pytest.raises(pki.PKIUnavailable):
            pki._acquire(root, cancel_event=stopped)
    with pki._acquire(root):
        pass


def test_cancelled_status_does_not_change_revocation(enrollment_store):
    import threading
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_operator_management as manage
    root, server, ca, work = enrollment_store
    operator = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                                     server.ca_sha256, ca.ca_sha256)
    args = (root, "operator-1", server.ca_sha256, ca.ca_sha256)
    stopped = threading.Event()
    stopped.set()
    with pytest.raises(pki.PKIUnavailable):
        manage.manage_operator(*args, cancel_event=stopped)
    with pytest.raises(pki.PKIUnavailable):
        manage.manage_operator(*args, revoke_sha256=operator.certificate_sha256,
                               cancel_event=stopped)
    assert manage.manage_operator(*args).status == "valid"


@pytest.mark.parametrize("capture", [False, True])
def test_read_only_crypto_child_cancelled_and_reaped(tmp_path, monkeypatch, capture):
    """Real controlled child exercises the OpenSSL runner cancellation path."""
    import threading
    stopped = threading.Event()
    children = []
    original = subprocess.Popen
    def spawn(*args, **kwargs):
        child = original(*args, **kwargs)
        children.append(child)
        stopped.set()
        return child
    with monkeypatch.context() as patch:
        patch.setattr(pki.subprocess, "Popen", spawn)
        with pki._openssl_read_only_scope(stopped):
            with pytest.raises(pki.PKIUnavailable):
                pki._openssl(sys.executable, tmp_path, "-c", "import time; time.sleep(60)",
                             capture=capture)
    assert len(children) == 1 and children[0].returncode is not None
    assert pki._READ_ONLY_CANCEL.get() is None
    assert pki._openssl(shutil.which("openssl"), tmp_path, "version", capture=True).startswith(b"OpenSSL")


def test_read_only_crypto_scope_pre_cancel_and_normal_success(tmp_path, monkeypatch):
    import threading
    stopped = threading.Event()
    stopped.set()
    def unexpected(*args, **kwargs):
        pytest.fail("pre-cancelled operation spawned a child")
    with monkeypatch.context() as patch:
        patch.setattr(pki.subprocess, "Popen", unexpected)
        with pki._openssl_read_only_scope(stopped):
            with pytest.raises(pki.PKIUnavailable):
                pki._openssl(shutil.which("openssl"), tmp_path, "version", capture=True)
    stopped.clear()
    with pki._openssl_read_only_scope(stopped):
        assert pki._openssl(shutil.which("openssl"), tmp_path, "version", capture=True).startswith(b"OpenSSL")
    assert pki._READ_ONLY_CANCEL.get() is None


def test_registry_read_only_crypto_cancellation_releases_lease(enrollment_store, monkeypatch):
    """Cancel a real child in the status scope; then verify real PKI unchanged."""
    import threading
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_operator_management as manage
    root, server, ca, work = enrollment_store
    operator = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                                     server.ca_sha256, ca.ca_sha256)
    args = (root, "operator-1", server.ca_sha256, ca.ca_sha256)
    before = _bytes(server.directory)
    stopped = threading.Event()
    children = []
    original = subprocess.Popen
    def slow_child(command, **kwargs):
        assert pki._READ_ONLY_CANCEL.get() is stopped
        child = original([sys.executable, "-c", "import time; time.sleep(60)"], **kwargs)
        children.append(child)
        stopped.set()
        return child
    with monkeypatch.context() as patch:
        patch.setattr(pki.subprocess, "Popen", slow_child)
        with pytest.raises(pki.PKIUnavailable):
            manage.manage_operator(*args, cancel_event=stopped)
    assert len(children) == 1 and children[0].returncode is not None
    assert pki._READ_ONLY_CANCEL.get() is None
    assert _bytes(server.directory) == before
    assert manage.manage_operator(*args).status == "valid"
    assert manage.manage_operator(*args, revoke_sha256=operator.certificate_sha256).status == "revoked"


def test_registry_metadata_combined_query_preserves_verified_fields(enrollment_store, monkeypatch):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_operator_management as manage
    root, server, ca, work = enrollment_store
    operator = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                                     server.ca_sha256, ca.ca_sha256)
    original = manage._openssl
    calls = []
    def observe(*args, **kwargs):
        result = original(*args, **kwargs)
        if "-serial" in args and "certificate.pem" in args:
            calls.append(args)
            assert "-subject" in args and "-startdate" in args and "-enddate" in args
        return result
    with monkeypatch.context() as patch:
        patch.setattr(manage, "_openssl", observe)
        status = manage.manage_operator(root, "operator-1", server.ca_sha256, ca.ca_sha256)
    assert len(calls) == 1
    assert status.status == "valid"
    assert status.serial == operator.serial
    assert status.certificate_sha256 == operator.certificate_sha256

    # Unexpected combined output is unavailable, never an allow result.
    def malformed(*args, **kwargs):
        output = original(*args, **kwargs)
        if "-serial" in args and "certificate.pem" in args:
            return output + b"unexpected\n"
        return output
    with monkeypatch.context() as patch:
        patch.setattr(manage, "_openssl", malformed)
        with pytest.raises(pki.PKIUnavailable):
            manage.manage_operator(root, "operator-1", server.ca_sha256, ca.ca_sha256)
    assert manage.manage_operator(root, "operator-1", server.ca_sha256, ca.ca_sha256,
                                  revoke_sha256=operator.certificate_sha256).status == "revoked"


def test_registry_maintenance_environment_policy_and_digest(enrollment_store):
    from czjLLM.job_manager.central_managed_config import (
        maintenance_from_environment, registry_config_digest, registry_from_environment,
    )
    root, server, ca, _ = enrollment_store
    env = {"GLM_WEB_REMOTE": "mtls", "GLM_WEB_HOST": "127.0.0.1",
           "GLM_CENTRAL_OPERATOR_PKI_DIR": str(root),
           "GLM_CENTRAL_SERVER_CA_SHA256": server.ca_sha256,
           "GLM_CENTRAL_CLIENT_CA_SHA256": ca.ca_sha256}
    gate, port = registry_from_environment(env)
    assert maintenance_from_environment(env, registry_configured=True) == (None, 3600)
    for updates, expected in (
        ({"GLM_CENTRAL_MAINTENANCE_DAYS": "30"}, (30, 3600)),
        ({"GLM_CENTRAL_MAINTENANCE_DAYS": "1", "GLM_CENTRAL_MAINTENANCE_INTERVAL": "86400"}, (1, 86400)),
    ):
        assert maintenance_from_environment(dict(env, **updates), registry_configured=True) == expected
    for updates in (
        {"GLM_CENTRAL_MAINTENANCE_INTERVAL": "60"},
        {"GLM_CENTRAL_MAINTENANCE_DAYS": ""},
        {"GLM_CENTRAL_MAINTENANCE_DAYS": "0"},
        {"GLM_CENTRAL_MAINTENANCE_DAYS": "91"},
        {"GLM_CENTRAL_MAINTENANCE_DAYS": "30", "GLM_CENTRAL_MAINTENANCE_INTERVAL": "86401"},
    ):
        with pytest.raises(ValueError):
            maintenance_from_environment(dict(env, **updates), registry_configured=True)
    with pytest.raises(ValueError):
        maintenance_from_environment({"GLM_CENTRAL_MAINTENANCE_DAYS": "30"}, registry_configured=False)
    values = [registry_config_digest(gate, port, maintenance_days=days,
                                     maintenance_interval=interval)
              for days, interval in ((None, 3600), (30, 3600), (30, 60), (15, 60))]
    assert len(set(values)) == 4
    previous = [1, str(Path(gate.directory)), gate.host, port, gate.server_pin, gate.client_pin]
    old = hashlib.sha256(json.dumps(previous, ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()
    assert old not in values


def test_registry_maintenance_autostart_and_exact_policy_reuse(enrollment_store):
    import tempfile
    import time
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager.central_operator_gate import OperatorRegistryTLS
    from czjLLM.job_manager.central_service_client import ensure_service, publish_reconnecting
    from czjLLM.job_manager.central_managed_config import registry_config_digest
    from czjLLM.job_manager import central_service as service
    from czjLLM.job_manager.central_run_registry import RunObservation
    root, server, ca, work = enrollment_store
    enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                           server.ca_sha256, ca.ca_sha256)
    gate = OperatorRegistryTLS(str(root), "127.0.0.1", server.ca_sha256, ca.ca_sha256)
    with tempfile.TemporaryDirectory(prefix="glm-maint-policy-") as private:
        runtime = Path(private)/"run"
        try:
            options = dict(dashboard_port=0, operator_registry=gate, maintenance_days=30,
                           maintenance_interval=60)
            assert ensure_service(runtime, idle_timeout=8, startup_timeout=10, **options)
            assert service.query_registry_config(runtime) == registry_config_digest(
                gate, 0, maintenance_days=30, maintenance_interval=60)
            assert ensure_service(runtime, **options)
            assert not ensure_service(runtime, **dict(options, maintenance_days=15))
            assert not ensure_service(runtime, **dict(options, maintenance_interval=120))
            assert not ensure_service(runtime, dashboard_port=0, operator_registry=gate)
            assert publish_reconnecting(runtime, "a"*32, "b"*32, RunObservation(1, 8, 4, 2),
                                        **dict(options, maintenance_days=15)) is None
            assert not service.query_service_snapshot(runtime)["runs"]
            assert service.query_dashboard_link(runtime).startswith("https://")
        finally:
            deadline = time.monotonic()+25
            while service.probe_service(runtime) and time.monotonic()<deadline:
                time.sleep(0.1)
            assert not service.probe_service(runtime)


def test_registry_bound_registration_real_daemon_and_probe_race(enrollment_store, monkeypatch):
    import tempfile
    import time
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_service as service
    from czjLLM.job_manager import central_service_client as client
    from czjLLM.job_manager.central_operator_gate import OperatorRegistryTLS
    from czjLLM.job_manager.central_managed_config import registry_config_digest
    from czjLLM.job_manager.central_registration_ipc import encode_registration, BOUND_REGISTRATION_PREFIX
    from czjLLM.job_manager.central_run_registry import RunObservation
    root, server, ca, work = enrollment_store
    enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                          server.ca_sha256, ca.ca_sha256)
    gate = OperatorRegistryTLS(str(root), "127.0.0.1", server.ca_sha256, ca.ca_sha256)
    digest = registry_config_digest(gate, 0)
    wrong = registry_config_digest(gate, 0, maintenance_days=30)
    rid, generation = "a"*32, "b"*32
    observation = RunObservation(1, 8, 4, 2)
    with tempfile.TemporaryDirectory(prefix="glm-bound-ipc-") as private:
        for managed in (False, True):
            runtime = Path(private)/("managed" if managed else "local")
            command = (_registry_service_command(runtime, root, server.ca_sha256, ca.ca_sha256)
                       if managed else [sys.executable, "-m", "czjLLM.job_manager.central_service",
                                        str(runtime), "--idle-timeout", "60", "--dashboard-port", "0"])
            child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
            try:
                deadline = time.monotonic()+30
                while not service.probe_service(runtime) and time.monotonic()<deadline:
                    time.sleep(0.1)
                assert service.probe_service(runtime)
                assert service.publish_service(runtime, rid, generation, observation,
                          register=True, expected_config=wrong) == "configuration_mismatch"
                malformed = BOUND_REGISTRATION_PREFIX+b"z"*64+b":"+encode_registration(
                    rid, generation, observation, register=True)
                assert service._status_reply(service._exchange(runtime, malformed)) == "invalid_request"
                assert not service.query_service_snapshot(runtime)["runs"]
                # Inject stale successful readiness; real receiver and mutation.
                with monkeypatch.context() as patch:
                    patch.setattr(client, "ensure_service", lambda *a, **kw: True)
                    result = client.publish_reconnecting(runtime, rid, generation, observation,
                                                          dashboard_port=0, operator_registry=gate)
                assert result == ("accepted" if managed else "configuration_mismatch")
                if managed:
                    updated = RunObservation(2, 8, 5, 3)
                    assert service.publish_service(runtime, rid, generation, updated,
                                  expected_config=wrong) == "configuration_mismatch"
                    assert service.publish_service(runtime, rid, generation, updated,
                                  expected_config=digest) == "accepted"
                    assert service.publish_service(runtime, rid, generation, updated,
                                  expected_config=digest) == "duplicate"
                else:
                    assert not service.query_service_snapshot(runtime)["runs"]
                    assert service.publish_service(runtime, rid, generation, observation,
                                                    register=True) == "accepted"
                assert child.poll() is None
            finally:
                if child.poll() is None:
                    child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)


@pytest.mark.parametrize("pin", ["", "0"*63, "A"*64, "z"*64, True])
def test_bound_registration_encoder_refuses_bad_pin(pin):
    from czjLLM.job_manager.central_registration_ipc import encode_registration
    from czjLLM.job_manager.central_run_registry import RunObservation
    with pytest.raises(ValueError):
        encode_registration("a"*32, "b"*32, RunObservation(1, 8, 4, 2), expected_config=pin)


def test_registry_bound_detail_updates_real_daemon(enrollment_store):
    import tempfile
    import time
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_service as service
    from czjLLM.job_manager.central_operator_gate import OperatorRegistryTLS
    from czjLLM.job_manager.central_managed_config import registry_config_digest
    from czjLLM.job_manager.central_registration_ipc import BOUND_DETAIL_PREFIX
    from czjLLM.job_manager.central_diagnostics import DiagnosticObservation
    from czjLLM.job_manager.central_quality_reader import unknown
    from czjLLM.job_manager.central_run_registry import RunObservation
    root, server, ca, work = enrollment_store
    enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                          server.ca_sha256, ca.ca_sha256)
    gate = OperatorRegistryTLS(str(root), "127.0.0.1", server.ca_sha256, ca.ca_sha256)
    digest = registry_config_digest(gate, 0)
    wrong = registry_config_digest(gate, 0, maintenance_days=30)
    rid, gen = "a"*32, "b"*32
    obs = DiagnosticObservation(1, (0,0,0,0,0), (0,0,0), ("observed",0,0,None,None))
    groups = {"scope":"current_audit_observed_groups","aliases":"ephemeral_per_scan_generation",
              "group_limit":32,"status":"observed","total_rows":0,"unidentified_rows":0,
              "omitted_rows":0,"grouped_rows":0,"groups":[]}
    workers = {"scope":"visible_page_last_observed","count":0,"omitted":0,
               "running_rows_without_observations":0,"calls":[]}
    with tempfile.TemporaryDirectory(prefix="glm-bound-detail-") as private:
        for managed in (False, True):
            runtime = Path(private)/("managed" if managed else "local")
            command = (_registry_service_command(runtime, root, server.ca_sha256, ca.ca_sha256)
                       if managed else [sys.executable, "-m", "czjLLM.job_manager.central_service",
                                        str(runtime), "--idle-timeout", "60", "--dashboard-port", "0"])
            child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
            try:
                deadline = time.monotonic()+30
                while not service.probe_service(runtime) and time.monotonic()<deadline:
                    time.sleep(0.1)
                assert service.probe_service(runtime)
                assert service.publish_service(runtime, rid, gen, RunObservation(1,8,4,2),
                                               register=True) == "accepted"
                # Legacy same-UID access deliberately retained. Set detail
                # sequence only via the tested publication path.
                calls = [
                    (service.publish_diagnostic, service.query_diagnostic, (obs,)),
                    (service.publish_comparison, service.query_comparison, (1,groups)),
                    (service.publish_worker_activity, service.query_worker_activity, (1,workers)),
                    (service.publish_quality, service.query_quality, (1,unknown("unverified"))),
                ]
                for publish, query, args in calls:
                    assert publish(runtime,rid,gen,*args,expected_config=wrong) == "configuration_mismatch"
                    assert query(runtime,rid)["status"] == "unreported"
                    if not managed:
                        assert publish(runtime,rid,gen,*args,expected_config=digest) == "configuration_mismatch"
                        assert query(runtime,rid)["status"] == "unreported"
                        assert publish(runtime,rid,gen,*args) == "accepted"
                    else:
                        assert publish(runtime,rid,gen,*args,expected_config=digest) == "accepted"
                        assert publish(runtime,rid,gen,*args,expected_config=digest) == "duplicate"
                    assert query(runtime,rid)["status"] == "reported"
                malformed = BOUND_DETAIL_PREFIX+digest.encode("ascii")+b":ping"
                assert service._status_reply(service._exchange(runtime,malformed)) == "invalid_request"
                nested = BOUND_DETAIL_PREFIX+digest.encode("ascii")+b":"+malformed
                assert service._status_reply(service._exchange(runtime,nested)) == "invalid_request"
            finally:
                if child.poll() is None:
                    child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)


def test_registry_bound_detail_runtime_reporter_policy(enrollment_store):
    from czjLLM.job_manager.central_runtime_monitor import CentralRuntimeMonitor
    from czjLLM.job_manager.central_operator_gate import OperatorRegistryTLS
    from czjLLM.job_manager.central_managed_config import registry_config_digest
    root, server, ca, work = enrollment_store
    gate = OperatorRegistryTLS(str(root), "127.0.0.1", server.ca_sha256, ca.ca_sha256)
    runtime = CentralRuntimeMonitor(work/"run", dashboard_port=9010,
        operator_registry=gate, maintenance_days=30, maintenance_interval=60)
    runtime.configure_documents(work/"meter.json", work/"audit.jsonl")
    expected = registry_config_digest(gate,9010,maintenance_days=30,maintenance_interval=60)
    assert runtime._document_reporter._binding == {"expected_config":expected}
    assert runtime._quality_reporter._binding == {"expected_config":expected}
    legacy = CentralRuntimeMonitor(work/"legacy")
    legacy.configure_documents(work/"meter.json",work/"audit.jsonl")
    assert legacy._document_reporter._binding == legacy._quality_reporter._binding == {}


def test_bound_detail_preserves_individual_size_and_operation_limits():
    from czjLLM.job_manager.central_registration_ipc import bind_detail_update, BOUND_DETAIL_PREFIX
    from czjLLM.job_manager import central_audit_comparison as comparison
    from czjLLM.job_manager import central_worker_activity as activity
    from czjLLM.job_manager import central_quality_protocol as quality
    from czjLLM.job_manager.central_diagnostics import WRITE_PREFIX, MAX_DIAGNOSTIC_PACKET
    for prefix, limit in ((comparison.WRITE,comparison.MAX_COMPARISON_PACKET),
                          (activity.WRITE,activity.MAX_PACKET),(quality.WRITE,quality.MAX_PACKET),
                          (WRITE_PREFIX,MAX_DIAGNOSTIC_PACKET)):
        wire = prefix+b"x"*(limit-len(prefix))
        assert bind_detail_update(wire,"a"*64) == BOUND_DETAIL_PREFIX+b"a"*64+b":"+wire
        with pytest.raises(ValueError):
            bind_detail_update(wire+b"x","a"*64)
    for wire in (b"ping",comparison.READ+b"a"*32,BOUND_DETAIL_PREFIX+b"a"*64+b":ping"):
        with pytest.raises(ValueError):
            bind_detail_update(wire,"a"*64)


@pytest.mark.parametrize("published", [False, True], ids=["disposable-stage", "published-new-store"])
def test_verified_backup_stage_real_https_admission(enrollment_store, tmp_path, published):
    """Both disposable and published recovery enforce the operator history."""
    import http.client
    from contextlib import nullcontext
    from urllib.parse import urlsplit
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_operator_management as manage
    from czjLLM.job_manager import central_operator_renewal as renew
    from czjLLM.job_manager import central_pki_backup as backup
    from czjLLM.job_manager import central_pki_backup_verify as verify
    from czjLLM.job_manager import central_pki_offline_recovery as recover
    from czjLLM.job_manager import central_pki_recovery_state as state
    from czjLLM.job_manager.central_operator_gate import OperatorRegistryTLS
    from czjLLM.job_manager.central_dashboard import DashboardServer
    root, server, ca, work = enrollment_store
    pins = (server.ca_sha256, ca.ca_sha256)
    old = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(), *pins)
    current = renew.renew_operator(root, "operator-1", _new_operator_csr(work, "restored-current"),
                                   *pins, old.certificate_sha256)
    revoked = enroll.enroll_operator(root, "operator-2", _new_operator_csr(work, "restored-revoked"), *pins)
    assert manage.manage_operator(root, "operator-2", *pins,
                          revoke_sha256=revoked.certificate_sha256).status == "revoked"
    source_before = {p.relative_to(root).as_posix(): p.read_bytes()
                     for p in root.rglob("*") if p.is_file()}
    offline = tmp_path/"offline"
    offline.mkdir(mode=0o700)
    workspace = tmp_path/"verify"
    workspace.mkdir(mode=0o700)
    archive = offline/"backup.zip"
    exported = backup.export_backup(root, "127.0.0.1", *pins, archive,
                                    confirm_private_backup=True)
    archive_before = archive.read_bytes()

    def client_context(cert, key):
        ctx = ssl.create_default_context(cafile=str(server.ca))
        ctx.load_cert_chain(str(cert),str(key))
        return ctx
    contexts = (
        (client_context(old.certificate, work/"device.key"),403),
        (client_context(current.certificate, work/"restored-current.key"),200),
        (client_context(revoked.certificate, work/"restored-revoked.key"),403),
    )
    target = workspace/"published-store"
    if published:
        independent = state.capture_operator_state(root, "127.0.0.1", *pins)
        assert recover.recover_new_store(archive, target, "127.0.0.1", *pins,
                    exported.archive_sha256, independent.sha256,
                    confirm_offline_recovery=True) == independent
        assert state.capture_operator_state(target, "127.0.0.1", *pins) == independent
        assert {p.relative_to(target).as_posix(): p.read_bytes()
                for p in target.rglob("*") if p.is_file()} == source_before
        stage_context = nullcontext((target, backup.inspect_backup_source(target, "127.0.0.1", *pins)))
    else:
        stage_context = verify._verified_backup_stage(archive, workspace, "127.0.0.1", *pins,
                    exported.archive_sha256, confirm_private_workspace=True)
    with stage_context as (stage, inventory):
        assert stage != root and workspace in stage.parents
        assert inventory == exported.inventory
        assert (inventory.operators, inventory.generations, inventory.revoked) == (2,3,1)
        gate = OperatorRegistryTLS(str(stage),"127.0.0.1",*pins)
        dashboard = DashboardServer(str(workspace),0,operator_registry=gate,
                                    snapshot_provider=lambda: {"runs":[]})
        dashboard.start_managed()
        try:
            url = urlsplit(dashboard.operator_url)
            def request(ctx, path, expected, bearer=True):
                conn = http.client.HTTPSConnection(url.hostname,url.port,context=ctx,timeout=30)
                try:
                    conn.connect()
                    assert hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest() == (
                        hashlib.sha256(ssl.PEM_cert_to_DER_cert(server.cert.read_text())).hexdigest())
                    headers = {"Authorization":"Bearer "+url.fragment} if bearer else {}
                    conn.request("GET",path,headers=headers)
                    response = conn.getresponse()
                    response.read()
                    assert response.status == expected
                finally:
                    conn.close()
            for ctx, expected in contexts:
                request(ctx,"/",expected)
                request(ctx,"/api/runs",expected)
            request(contexts[1][0],"/api/runs",401,bearer=False)
            # Revoke only the restored current leaf, not the source store.
            assert manage.manage_operator(stage,"operator-1",*pins,
                              revoke_sha256=current.certificate_sha256).status == "revoked"
            request(contexts[1][0],"/api/runs",403)
        finally:
            dashboard.close_managed()
    if published:
        assert list(workspace.iterdir()) == [target]
        assert manage.manage_operator(target,"operator-1",*pins).status == "revoked"
    else:
        assert not list(workspace.iterdir())
    assert archive.read_bytes() == archive_before
    assert source_before == {p.relative_to(root).as_posix(): p.read_bytes()
                             for p in root.rglob("*") if p.is_file()}
    assert manage.manage_operator(root,"operator-1",*pins).status == "valid"


def test_recovery_state_independent_pin_rejects_stale_enrollment_renewal_and_revocation(enrollment_store, tmp_path):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_operator_management as manage
    from czjLLM.job_manager import central_operator_renewal as renew
    from czjLLM.job_manager import central_pki_backup as backup
    from czjLLM.job_manager import central_pki_recovery_state as state
    root, server, ca, work = enrollment_store
    pins = (server.ca_sha256, ca.ca_sha256)
    args = (root, "127.0.0.1", *pins)
    first = enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(), *pins)
    offline = tmp_path/"state-offline"
    offline.mkdir(mode=0o700)
    workspace = tmp_path/"state-verify"
    workspace.mkdir(mode=0o700)

    def capture():
        return state.capture_operator_state(*args)

    def export(name):
        file = offline/name
        result = backup.export_backup(*args, file, confirm_private_backup=True)
        return file, result.archive_sha256

    def verify(snapshot, pin):
        return state.verify_recovery_state(snapshot[0], workspace, args[1], *pins,
                          snapshot[1], pin, confirm_private_workspace=True)

    original = capture()
    assert capture() == original
    old = export("old.zip")
    assert verify(old, original.sha256) == original
    pki.renew_server_identity(root, args[1], pins[0])
    assert capture() == original
    enroll.enroll_operator(root, "operator-2", _new_operator_csr(work, "state-second"), *pins)
    enrolled = capture()
    assert enrolled.operators == 2 and enrolled.sha256 != original.sha256
    with pytest.raises(pki.PKIUnavailable):
        verify(old, enrolled.sha256)
    pre_renewal = export("pre-renewal.zip")
    current = renew.renew_operator(root, "operator-1", _new_operator_csr(work, "state-next"),
                                    *pins, first.certificate_sha256)
    renewed = capture()
    assert renewed.generations == 3 and renewed.sha256 != enrolled.sha256
    with pytest.raises(pki.PKIUnavailable):
        verify(pre_renewal, renewed.sha256)
    pre_revoke = export("pre-revoke.zip")
    manage.manage_operator(root, "operator-1", *pins, revoke_sha256=current.certificate_sha256)
    revoked = capture()
    assert revoked.revoked == 1 and revoked.sha256 != renewed.sha256
    with pytest.raises(pki.PKIUnavailable):
        verify(pre_revoke, revoked.sha256)
    latest = export("latest.zip")
    assert verify(latest, revoked.sha256) == revoked
    with pytest.raises(pki.PKIUnavailable):
        verify(latest, "0"*64)
    assert not list(workspace.iterdir())
    # A stale reference still matches the old snapshot, deliberately.
    assert verify(old, original.sha256) == original
    assert capture() == revoked


def test_recovery_state_cli_reports_no_freshness_or_live_restore(enrollment_store, capsys):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_pki_recovery_state as state
    root, server, ca, work = enrollment_store
    enroll.enroll_operator(root, "operator-1", (work/"device.csr").read_bytes(),
                          server.ca_sha256, ca.ca_sha256)
    args = ["capture", str(root), "--host", "127.0.0.1",
            "--expected-server-ca-sha256", server.ca_sha256,
            "--expected-client-ca-sha256", ca.ca_sha256]
    assert state.main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "captured"
    assert report["operators"] == 1 and len(report["operator_state_sha256"]) == 64
    assert report["freshness_proven"] is report["live_restore_performed"] is False
    assert "operator-1" not in json.dumps(report)
    assert str(root) not in json.dumps(report)


def test_backup_export_state_receipt_matches_exact_archive_during_real_revocation_wait(enrollment_store, tmp_path, monkeypatch):
    import queue
    import threading
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_operator_management as manage
    from czjLLM.job_manager import central_pki_backup as backup
    from czjLLM.job_manager import central_pki_recovery_state as state
    root, server, ca, work = enrollment_store
    pins = (server.ca_sha256, ca.ca_sha256)
    op = enroll.enroll_operator(root,"operator-1",(work/"device.csr").read_bytes(),*pins)
    args = (root,"127.0.0.1",*pins)
    before = state.capture_operator_state(*args)
    private = tmp_path/"paired-backup"
    private.mkdir(mode=0o700)
    workspace = tmp_path/"paired-verify"
    workspace.mkdir(mode=0o700)
    target = private/"backup.zip"
    conflict = threading.Event()
    outcome = queue.Queue()
    original_try = pki.SingletonLease.try_acquire
    original_link = backup.os.link

    def revoke():
        try:
            outcome.put(manage.manage_operator(root,"operator-1",*pins,
                            revoke_sha256=op.certificate_sha256))
        except Exception as exc:
            outcome.put(exc)

    worker = threading.Thread(target=revoke,daemon=True)

    def observe(cls, directory):
        lease = original_try(directory)
        if threading.current_thread() is worker and Path(directory) == root and lease is None:
            conflict.set()
        return lease

    def publish(source, destination, **kwargs):
        if Path(destination) == target:
            worker.start()
            assert conflict.wait(10)
            assert outcome.empty()
        return original_link(source,destination,**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(pki.SingletonLease,"try_acquire",classmethod(observe))
        patch.setattr(backup.os,"link",publish)
        try:
            exported = backup.export_backup(*args,target,confirm_private_backup=True)
        finally:
            if worker.ident is not None:
                worker.join(timeout=30)
    assert not worker.is_alive()
    result = outcome.get(timeout=1)
    assert isinstance(result,manage.OperatorStatus) and result.status == "revoked"
    assert exported.operator_state_sha256 == before.sha256
    assert exported.archive_sha256 == hashlib.sha256(target.read_bytes()).hexdigest()
    assert state.verify_recovery_state(target,workspace,args[1],*pins,exported.archive_sha256,
                 exported.operator_state_sha256,confirm_private_workspace=True) == before
    after = state.capture_operator_state(*args)
    assert after.revoked == 1 and after.sha256 != before.sha256
    with pytest.raises(pki.PKIUnavailable):
        state.verify_recovery_state(target,workspace,args[1],*pins,exported.archive_sha256,
                                    after.sha256,confirm_private_workspace=True)
    assert not list(workspace.iterdir())


def test_backup_cli_returns_paired_receipts(enrollment_store, tmp_path, capsys):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_pki_backup as backup
    from czjLLM.job_manager import central_pki_recovery_state as state
    root,server,ca,work = enrollment_store
    pins = (server.ca_sha256,ca.ca_sha256)
    enroll.enroll_operator(root,"operator-1",(work/"device.csr").read_bytes(),*pins)
    private = tmp_path/"paired-cli"
    private.mkdir(mode=0o700)
    target = private/"backup.zip"
    assert backup.main([str(root),"--host","127.0.0.1","--expected-server-ca-sha256",pins[0],
                        "--expected-client-ca-sha256",pins[1],"--export-file",str(target),
                        "--confirm-private-backup"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "exported"
    assert report["archive_sha256"] == hashlib.sha256(target.read_bytes()).hexdigest()
    assert report["operator_state_sha256"] == state.capture_operator_state(root,"127.0.0.1",*pins).sha256
    assert report["freshness_proven"] is report["restore_verified"] is False
    assert "operator-1" not in json.dumps(report)


def test_offline_recovery_new_store_no_clobber_and_stale_pin(enrollment_store,tmp_path):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_operator_management as manage
    from czjLLM.job_manager import central_operator_renewal as renew
    from czjLLM.job_manager import central_pki_backup as backup
    from czjLLM.job_manager import central_pki_recovery_state as state
    from czjLLM.job_manager import central_pki_offline_recovery as recover
    root, server, ca, work = enrollment_store
    pins = (server.ca_sha256,ca.ca_sha256)
    args = (root,"127.0.0.1",*pins)
    old = enroll.enroll_operator(root,"operator-1",(work/"device.csr").read_bytes(),*pins)
    current = renew.renew_operator(root,"operator-1",_new_operator_csr(work,"recovery-current"),
                                    *pins,old.certificate_sha256)
    private = tmp_path/"recovery-private"
    private.mkdir(mode=0o700)
    offline = tmp_path/"recovery-archives"
    offline.mkdir(mode=0o700)
    old_archive = offline/"old.zip"
    before = backup.export_backup(*args,old_archive,confirm_private_backup=True)
    manage.manage_operator(root,"operator-1",*pins,revoke_sha256=current.certificate_sha256)
    latest_archive = offline/"latest.zip"
    latest = backup.export_backup(*args,latest_archive,confirm_private_backup=True)
    expected = state.capture_operator_state(*args)
    target = private/"new-store"
    raw = latest_archive.read_bytes()
    original = {p.relative_to(root).as_posix():p.read_bytes()
                for p in root.rglob("*") if p.is_file()}
    with pytest.raises(pki.PKIUnavailable):
        recover.recover_new_store(old_archive,target,args[1],*pins,before.archive_sha256,
                    expected.sha256,confirm_offline_recovery=True)
    assert not list(private.iterdir())
    with pytest.raises(pki.PKIUnavailable):
        recover.recover_new_store(latest_archive,target,args[1],*pins,latest.archive_sha256,expected.sha256)
    assert not target.exists()
    assert recover.recover_new_store(latest_archive,target,args[1],*pins,latest.archive_sha256,
                    expected.sha256,confirm_offline_recovery=True) == expected
    assert state.capture_operator_state(target,args[1],*pins) == expected
    assert manage.manage_operator(target,"operator-1",*pins).status == "revoked"
    assert {p.relative_to(target).as_posix():p.read_bytes()
            for p in target.rglob("*") if p.is_file()} == original
    assert list(private.iterdir()) == [target]
    assert latest_archive.read_bytes() == raw
    for dest in (target,root,root/"new-store"):
        with pytest.raises(pki.PKIUnavailable):
            recover.recover_new_store(latest_archive,dest,args[1],*pins,latest.archive_sha256,
                        expected.sha256,confirm_offline_recovery=True)
    assert {p.relative_to(root).as_posix():p.read_bytes()
            for p in root.rglob("*") if p.is_file()} == original


def test_offline_recovery_atomic_race_and_post_publication_failure(enrollment_store,tmp_path,monkeypatch):
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager import central_pki_backup as backup
    from czjLLM.job_manager import central_pki_recovery_state as state
    from czjLLM.job_manager import central_pki_offline_recovery as recover
    root,server,ca,work = enrollment_store
    pins = (server.ca_sha256,ca.ca_sha256)
    enroll.enroll_operator(root,"operator-1",(work/"device.csr").read_bytes(),*pins)
    offline = tmp_path/"recovery-offline"
    offline.mkdir(mode=0o700)
    private = tmp_path/"recovery-targets"
    private.mkdir(mode=0o700)
    archive = offline/"backup.zip"
    exported = backup.export_backup(root,"127.0.0.1",*pins,archive,confirm_private_backup=True)
    target = private/"raced"
    original = recover._publish_noreplace
    def race(source,destination):
        destination.mkdir(mode=0o700)
        original(source,destination)
    with monkeypatch.context() as patch:
        patch.setattr(recover,"_publish_noreplace",race)
        with pytest.raises(pki.PKIUnavailable):
            recover.recover_new_store(archive,target,"127.0.0.1",*pins,exported.archive_sha256,
                        exported.operator_state_sha256,confirm_offline_recovery=True)
    assert target.is_dir() and not list(target.iterdir())
    assert list(private.iterdir()) == [target]
    target.rmdir()
    target = private/"durability-uncertain"
    original_sync = recover._sync_dir
    def fail_parent(path):
        if path == private:
            raise OSError("fixture post-publication failure")
        original_sync(path)
    with monkeypatch.context() as patch:
        patch.setattr(recover,"_sync_dir",fail_parent)
        with pytest.raises(pki.PKIUnavailable):
            recover.recover_new_store(archive,target,"127.0.0.1",*pins,exported.archive_sha256,
                        exported.operator_state_sha256,confirm_offline_recovery=True)
    assert target.is_dir()
    assert state.capture_operator_state(target,"127.0.0.1",*pins).sha256 == exported.operator_state_sha256
    assert list(private.iterdir()) == [target]

def test_central_security_fixture_receipt_rejects_incomplete_or_skipped():
    import xml.etree.ElementTree as ET
    from czjLLM.cli_tools import central_security_fixture_acceptance as acceptance
    suite = ET.Element("testsuite", tests=str(len(acceptance.TESTS)),
                       failures="0", errors="0", skipped="0")
    for name in acceptance.TESTS:
        ET.SubElement(suite, "testcase", classname="tests.job_manager.test_central_pki", name=name)
    assert acceptance._complete_report(ET.tostring(suite))
    first = suite[0]
    ET.SubElement(first, "skipped")
    assert not acceptance._complete_report(ET.tostring(suite))
    first.remove(first[0])
    first.set("name", acceptance.TESTS[1])
    assert not acceptance._complete_report(ET.tostring(suite))
    first.set("name", acceptance.TESTS[0])
    suite.remove(first)
    assert not acceptance._complete_report(ET.tostring(suite))
    assert not acceptance._complete_report(b"<!DOCTYPE a><a/>")
    assert not acceptance._complete_report(b"x" * (acceptance.MAX_REPORT + 1))
    assert not acceptance.collect("not-a-revision")


def test_standalone_lan_https_auto_identity_and_bearer(tmp_path):
    import http.client
    from czjLLM.job_manager.central_dashboard import DashboardServer, lan_from_environment
    env = {"GLM_WEB_REMOTE":"lan", "GLM_WEB_HOST":"127.0.0.1"}
    runtime = tmp_path/"runtime"
    root = tmp_path/"lan-pki"
    config = lan_from_environment(env,runtime,root)
    assert not root.exists()
    with DashboardServer(runtime,0,tls=config,
                         snapshot_provider=lambda: {"schema":1,"runs":[]}) as server:
        server.start_managed()
        identity = pki.ensure_server_identity(root,"127.0.0.1")
        original = _bytes(identity.directory)
        assert server.origin.startswith("https://127.0.0.1:")
        assert not (root/"client-ca-v1").exists()
        context = ssl.create_default_context(cafile=str(identity.ca))
        def get(path, headers=None, method="GET"):
            conn = http.client.HTTPSConnection("127.0.0.1",server.server_port,
                                               context=context,timeout=5)
            try:
                conn.request(method,path,headers=headers or {})
                response = conn.getresponse()
                return response.status,response.read()
            finally:
                conn.close()
        status, page = get("/")
        assert status == 200 and b'id="lan-access"' in page
        assert b'type="password"' in page and server.access.encode() not in page
        status, script = get("/dashboard.js")
        assert status == 200 and b"requestAccess" in script
        assert server.access.encode() not in script
        assert b"localStorage" not in script and b"sessionStorage" not in script
        assert b"history.replaceState" in script and b"event.preventDefault()" in script
        assert get("/api/runs")[0] == 401
        assert get("/api/runs",{"Authorization":"Bearer invalid"})[0] == 401
        auth = {"Authorization":"Bearer "+server.access}
        assert get("/api/runs",auth)[0] == 200
        assert get("/api/runs",{**auth,"Origin":"https://example.invalid"})[0] == 403
        assert get("/api/runs",{**auth,"Host":"example.invalid"})[0] == 403
        assert get("/api/runs",auth,method="POST")[0] == 405
        untrusted = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        conn = http.client.HTTPSConnection("127.0.0.1",server.server_port,
                                           context=untrusted,timeout=5)
        try:
            with pytest.raises(ssl.SSLCertVerificationError):
                conn.request("GET","/")
        finally:
            conn.close()
    with DashboardServer(runtime,0,tls=config) as second:
        assert _bytes(identity.directory) == original
        assert second.origin.startswith("https://")
    for bad in ("0.0.0.0","8.8.8.8","::"):
        with pytest.raises(ValueError):
            lan_from_environment({**env,"GLM_WEB_HOST":bad},runtime,tmp_path/"other")
    for bad in ({"GLM_WEB_REMOTE":"on"},{"GLM_WEB_TLS_KEY":"conflict"},
                {"GLM_CENTRAL_OPERATOR_PKI_DIR":"conflict"}):
        with pytest.raises(ValueError):
            lan_from_environment({**env,**bad},runtime,tmp_path/"other")
    with pytest.raises(ValueError):
        lan_from_environment(env,runtime,runtime/"keys")
    assert not (tmp_path/"other").exists()


def test_managed_lan_autostart_and_bound_registration(tmp_path):
    import http.client
    import socket
    import tempfile
    import time
    from czjLLM.job_manager.central_lan_tls import LanMonitorTLS
    from czjLLM.job_manager.central_managed_config import lan_managed_from_environment, registry_config_digest
    from czjLLM.job_manager.central_service_client import ensure_service, publish_reconnecting
    from czjLLM.job_manager.central_service import probe_service, query_dashboard_link, query_registry_config
    from czjLLM.job_manager.central_run_registry import RunObservation
    root = tmp_path/"lan-pki"
    with tempfile.TemporaryDirectory(prefix="glm-lan-") as short:
        runtime = Path(short)/"run"
        env = {"GLM_WEB_REMOTE":"lan","GLM_WEB_HOST":"127.0.0.1",
               "GLM_CENTRAL_LAN_PKI_DIR":str(root),"GLM_WEB_PORT":"9010"}
        config, port = lan_managed_from_environment(env,runtime)
        assert type(config) is LanMonitorTLS and port == 9010 and not root.exists()
        for bad in ({"GLM_WEB_PORT":"0"},{"GLM_WEB_HOST":"0.0.0.0"},
                    {"GLM_CENTRAL_OPERATOR_PKI_DIR":"conflict"}):
            with pytest.raises(ValueError):
                lan_managed_from_environment({**env,**bad},runtime)
        # Port 0 is allowed only for internal fixture, not user ENV.
        try:
            assert ensure_service(runtime,idle_timeout=4,startup_timeout=10,
                                  dashboard_port=0,operator_registry=config)
            assert query_registry_config(runtime) == registry_config_digest(config,0)
            link = query_dashboard_link(runtime)
            assert link.startswith("https://127.0.0.1:")
            from urllib.parse import urlsplit
            url = urlsplit(link)
            ctx = ssl.create_default_context(cafile=str(root/"identity-v1"/"ca.pem"))
            rid, gen = "1"*32, "f"*32
            assert publish_reconnecting(runtime,rid,gen,RunObservation(1,5,5,5,"completed"),
                                        dashboard_port=0,operator_registry=config) == "accepted"
            conn = http.client.HTTPSConnection(url.hostname,url.port,context=ctx,timeout=5)
            try:
                conn.request("GET","/api/runs",headers={"Authorization":"Bearer "+url.fragment})
                resp = conn.getresponse()
                assert resp.status == 200
                assert json.loads(resp.read())["runs"][0]["run_id"] == rid
            finally:
                conn.close()
            other = LanMonitorTLS(config.host,tmp_path/"other")
            assert not ensure_service(runtime,dashboard_port=0,operator_registry=other)
            assert not (tmp_path/"other").exists()
            assert query_registry_config(runtime) == registry_config_digest(config,0)
            assert not (root/"client-ca-v1").exists()
        finally:
            deadline = time.monotonic()+20
            while probe_service(runtime) and time.monotonic()<deadline:
                time.sleep(0.1)
            assert not probe_service(runtime)
        # A plaintext listener must not be mistaken for LAN HTTPS.
        try:
            assert ensure_service(runtime,idle_timeout=2,dashboard_port=0)
            assert not ensure_service(runtime,dashboard_port=0,operator_registry=config)
            assert query_registry_config(runtime) is None
        finally:
            deadline = time.monotonic()+10
            while probe_service(runtime) and time.monotonic()<deadline:
                time.sleep(0.1)
            assert not probe_service(runtime)


def test_lan_automatic_renewal_preserves_ca_and_bearer(tmp_path, monkeypatch):
    from czjLLM.job_manager.central_dashboard import DashboardServer
    from czjLLM.job_manager.central_lan_tls import LanMonitorTLS
    import http.client
    import time
    root = tmp_path/"lan-pki"
    runtime = tmp_path/"runtime"
    identity = pki.ensure_server_identity(root,"127.0.0.1")
    original = _bytes(identity.directory)
    with monkeypatch.context() as m:
        m.setattr(pki,"SERVER_DAYS",7)
        pki.renew_server_identity(root,"127.0.0.1",identity.ca_sha256)
    short = _bytes(identity.directory)
    config = LanMonitorTLS("127.0.0.1",root)
    with DashboardServer(runtime,0,tls=config,snapshot_provider=lambda:{"schema":1,"runs":[]}) as server:
        token, old_pin, old_expiry = server.access, server._leaf_pin, server._leaf_expiry
        try:
            server.start_managed()
            deadline = time.monotonic()+20
            while server._leaf_pin == old_pin and time.monotonic()<deadline:
                time.sleep(0.05)
            assert server._leaf_pin != old_pin and server._leaf_expiry > old_expiry
            final = _bytes(identity.directory)
            assert final["server.pem"] != short["server.pem"]
            assert all(final[name] == original[name] for name in ("ca.pem","ca.key","server.key"))
            assert server.access == token
            context = ssl.create_default_context(cafile=str(identity.ca))
            conn = http.client.HTTPSConnection("127.0.0.1",server.server_port,context=context,timeout=5)
            try:
                conn.request("GET","/api/runs",headers={"Authorization":"Bearer "+token})
                response = conn.getresponse()
                assert response.status == 200
                response.read()
            finally:
                conn.close()
            # Existing invalid identity blocks discovery/admission, no new CA.
            identity.cert.write_bytes(b"invalid")
            assert not server.refresh_lan_tls()
            assert server.available_operator_url is None
            assert identity.cert.read_bytes() == b"invalid"
            assert identity.ca.read_bytes() == original["ca.pem"]
            identity.cert.write_bytes(final["server.pem"])
            assert server.refresh_lan_tls()
            assert server.available_operator_url.endswith("#"+token)
            # A disappeared store must not be provisioned during refresh.
            root.rename(tmp_path/"saved-pki")
            assert not server.refresh_lan_tls()
            assert not root.exists()
            assert server.available_operator_url is None
        finally:
            server.close_managed()


def test_lan_access_assets_are_separate_and_preserve_bearer():
    from czjLLM.job_manager.central_dashboard_assets import HTML, JS, LAN_HTML, LAN_JS
    assert 'id="lan-access"' not in HTML and "requestAccess" not in JS
    assert 'id="lan-access"' in LAN_HTML and 'type="password"' in LAN_HTML
    assert 'history.replaceState(null,"",location.pathname)' in LAN_JS
    assert 'if(res.status===401){requestAccess(' in LAN_JS
    assert 'event.preventDefault()' in LAN_JS
    assert 'key=value;lanForm.hidden=true' in LAN_JS
    assert 'key="";selected="";clear(message)' in LAN_JS
    assert 'if(lanForm.hidden)return;' in LAN_JS
    assert LAN_JS.count('Authorization:"Bearer "+key') == JS.count('Authorization:"Bearer "+key')
    assert "localStorage" not in LAN_JS and "sessionStorage" not in LAN_JS


def test_lan_diagnostics_no_start_no_bearer_and_config_match(tmp_path, monkeypatch):
    from czjLLM.cli_tools import central_lan_diagnostics as diag
    from czjLLM.job_manager.central_dashboard import DashboardServer
    from czjLLM.job_manager.central_lan_tls import LanMonitorTLS
    from czjLLM.job_manager.central_managed_config import registry_config_digest
    root, runtime = tmp_path/"lan-pki", tmp_path/"runtime"
    env = {"GLM_UI_MODE":"central","GLM_WEB_REMOTE":"lan",
           "GLM_WEB_HOST":"127.0.0.1","GLM_WEB_PORT":"9010",
           "GLM_CENTRAL_LAN_PKI_DIR":str(root)}
    monkeypatch.setattr(diag,"probe_service",lambda _:False)
    result = diag.collect(runtime,env)
    assert result["status"] == "registry_unavailable"
    assert not root.exists() and not runtime.exists()
    assert diag.collect(runtime,{**env,"GLM_WEB_HOST":"0.0.0.0"})["status"] == "invalid_configuration"
    monkeypatch.setattr(diag,"probe_service",lambda _:True)
    monkeypatch.setattr(diag,"query_registry_config",lambda _:"0"*64)
    assert diag.collect(runtime,env)["status"] == "configuration_mismatch"
    assert not root.exists()
    cfg = LanMonitorTLS("127.0.0.1",root)
    with DashboardServer(runtime,0,tls=cfg) as server:
        server.start_managed()
        try:
            env["GLM_WEB_PORT"] = str(server.server_port)
            monkeypatch.setattr(diag,"query_registry_config",
                                lambda _:registry_config_digest(cfg,server.server_port))
            result = diag.collect(runtime,env)
            assert result["status"] == "local_https_verified"
            assert result["https"] == "verified_api_denied"
            assert not result["windows_reachability_verified"]
            assert not result["browser_trust_verified"]
            serialized = json.dumps(result)
            assert server.access not in serialized and str(root) not in serialized
            monkeypatch.setattr(diag,"_local_bind",lambda _:False)
            result = diag.collect(runtime,env)
            assert result["status"] == "namespace_bind_unavailable"
            assert result["https"] == "not_checked"
        finally:
            server.close_managed()


def test_managed_lan_history_https_restart_and_readback(tmp_path,monkeypatch):
    """Real managed LAN TLS mode on loopback; no physical LAN or browser claim."""
    import http.client
    import socket
    import tempfile
    import time
    from contextlib import closing
    from urllib.parse import urlsplit
    from czjLLM.job_manager.central_managed_config import lan_managed_from_environment
    from czjLLM.job_manager.central_history_config import history_from_environment,managed_config_digest
    from czjLLM.job_manager.central_history_path import HISTORY_FILENAME,read_offline_history_page_v2
    from czjLLM.job_manager.central_terminal_history import decode_terminal_history
    from czjLLM.job_manager.central_history_metrics import aggregate_history_metrics
    from czjLLM.job_manager.central_history_owner import HistoryOwnerLease
    from czjLLM.job_manager.central_service import (
        probe_service,query_dashboard_link,query_registry_config,publish_service,publish_diagnostic,
    )
    from czjLLM.job_manager.central_run_registry import RunObservation
    from czjLLM.job_manager.central_diagnostics import DiagnosticObservation
    from czjLLM.job_manager import central_service_client as launcher

    def until(fn,timeout=15):
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            result=fn()
            if result:
                return result
            time.sleep(.05)
        pytest.fail("managed LAN history condition not observed",pytrace=False)

    root=tmp_path/"lan-pki"
    store=tmp_path/"history"
    with tempfile.TemporaryDirectory(prefix="glm-lan-history-") as short:
        runtime=Path(short)/"run"
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1",0))
            port=reservation.getsockname()[1]
        env={"GLM_WEB_REMOTE":"lan","GLM_WEB_HOST":"127.0.0.1",
             "GLM_WEB_PORT":str(port),"GLM_CENTRAL_LAN_PKI_DIR":str(root),
             "GLM_CENTRAL_HISTORY":"on","GLM_CENTRAL_HISTORY_DIR":str(store)}
        tls,port=lan_managed_from_environment(env,runtime)
        history=history_from_environment(env,runtime,dashboard_port=port,pki_dir=tls.directory)
        expected=managed_config_digest(tls,port,history=history)
        assert not root.exists() and not store.exists()
        children=[]
        original=subprocess.Popen
        def tracked(args,*a,**kw):
            if isinstance(args,list) and args[1:3]==["-m","czjLLM.job_manager.central_service"]:
                assert args[3]==str(runtime)
                proc=original(args,*a,**kw)
                children.append(proc)
                return proc
            return original(args,*a,**kw)
        monkeypatch.setattr(launcher.subprocess,"Popen",tracked)
        gen="f"*32
        running=RunObservation(1,2,2,1)
        terminal=RunObservation(2,2,2,2,"completed")
        def launch():
            ready=launcher.ensure_service(runtime,idle_timeout=6,startup_timeout=10,
                       dashboard_port=port,operator_registry=tls,history_config=history)
            if not ready:
                pytest.fail("managed LAN history launch failed; owned child return codes: "+
                            str([child.poll() for child in children]),pytrace=False)
            assert query_registry_config(runtime)==expected
            url=urlsplit(query_dashboard_link(runtime))
            assert url.scheme=="https" and url.hostname=="127.0.0.1" and url.port==port
            return url
        def request(url,path,token=None,extra=None,method="GET",context=None):
            headers={} if token is None else {"Authorization":"Bearer "+token}
            headers.update(extra or {})
            with closing(http.client.HTTPSConnection(url.hostname,url.port,timeout=5,
                            context=context if context is not None else verified)) as conn:
                conn.request(method,path,headers=headers)
                res=conn.getresponse()
                assert res.getheader("Cache-Control")=="no-store"
                raw=res.read(128*1024+1)
                assert len(raw)<=128*1024
                return res.status,raw
        def publish(rid,obs):
            return launcher.publish_reconnecting(runtime,rid,gen,obs,dashboard_port=port,
                        operator_registry=tls,history_config=history)
        def page(url):
            code,raw=request(url,"/api/history",url.fragment)
            return json.loads(raw) if code==200 else None
        def stop():
            until(lambda:not probe_service(runtime))
            assert children[-1].wait(timeout=5)==0
            assert not (runtime/"central-service.sock").exists()
        try:
            url=launch()
            rid="1"*32; keeper="2"*32
            assert publish(keeper,running)=="accepted"
            assert publish(rid,running)=="accepted"
            identity=pki.ensure_server_identity(root,"127.0.0.1")
            ca_bytes=identity.ca.read_bytes()
            verified=ssl.create_default_context(cafile=str(identity.ca))
            assert verified.check_hostname and verified.verify_mode==ssl.CERT_REQUIRED
            assert not (root/"client-ca-v1").exists()
            untrusted=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            with pytest.raises(ssl.SSLCertVerificationError):
                request(url,"/",context=untrusted)
            for path in ("/api/history","/api/history-health","/api/runs"):
                assert request(url,path)[0]==401
                assert request(url,path,"invalid")[0]==401
                assert request(url,path,url.fragment,{"Origin":"https://example.invalid"})[0]==403
                assert request(url,path,url.fragment,{"Host":"example.invalid"})[0]==403
                assert request(url,path,url.fragment,{"Sec-Fetch-Site":"cross-site"})[0]==403
                assert request(url,path,url.fragment,method="POST")[0]==405
            code,html=request(url,"/")
            assert code==200 and b'id="lan-access"' in html and b'id="history-panel"' in html
            assert b'id="history-health-panel"' in html and url.fragment.encode() not in html
            code,script=request(url,"/dashboard.js")
            assert code==200 and b"requestAccess" in script and b"queryHistoryHealth" in script
            assert url.fragment.encode() not in script and b"localStorage" not in script
            # Same daemon cannot be silently changed to history OFF or another store.
            assert not launcher.ensure_service(runtime,dashboard_port=port,operator_registry=tls)
            wrong=history_from_environment({**env,"GLM_CENTRAL_HISTORY_DIR":str(tmp_path/"other")},
                        runtime,dashboard_port=port,pki_dir=root)
            assert not launcher.ensure_service(runtime,dashboard_port=port,operator_registry=tls,history_config=wrong)
            assert not wrong.directory.exists()
            assert publish_service(runtime,"3"*32,gen,terminal,register=True)=="configuration_mismatch"
            assert publish_diagnostic(runtime,rid,gen,DiagnosticObservation(1,audit=("observed",4,1,None,None)),
                                      expected_config=expected)=="accepted"
            assert publish(rid,terminal)=="accepted"
            def accepted():
                code,raw=request(url,"/api/history-health",url.fragment)
                data=json.loads(raw)
                assert code==200 and data["independent_readback_verified"] is False
                assert str(store).encode() not in raw and url.fragment.encode() not in raw
                return data["writer"]["results"]["accepted"]==1
            until(accepted)
            first=until(lambda:page(url))
            assert [r["run_id"] for r in first["records"]]==[rid]
            assert first["aggregate"]["audit_counts"]=={"calls":4,"failures":1}
            assert publish(keeper,terminal)=="accepted"
            stop()
            saved=read_offline_history_page_v2(store)
            assert [r["run_id"] for r in decode_terminal_history(saved["terminal_packet"])["records"]]==[rid,keeper]
            before=(store/HISTORY_FILENAME).read_bytes()
            old_token=url.fragment
            url=launch()
            rid2="4"*32
            assert publish(rid2,running)=="accepted"
            assert identity.ca.read_bytes()==ca_bytes and url.fragment!=old_token
            assert request(url,"/api/history",old_token)[0]==401
            assert request(url,"/api/history-health",old_token)[0]==401
            old_page=until(lambda:page(url))
            assert [r["run_id"] for r in old_page["records"]]==[rid,keeper]
            assert (store/HISTORY_FILENAME).read_bytes()==before
            code,raw=request(url,"/api/history-health",url.fragment)
            health=json.loads(raw)
            assert code==200 and health["provision"]=="existing_v2"
            assert health["writer"]["submitted"]==0
            assert publish(rid2,terminal)=="accepted"
            stop()
            final=read_offline_history_page_v2(store)
            assert [r["run_id"] for r in decode_terminal_history(final["terminal_packet"])["records"]]==[rid,keeper,rid2]
            assert aggregate_history_metrics(final["terminal_packet"],final["metric_packets"])["audit_counts"]=={"calls":4,"failures":1}
            assert list(store.iterdir())==[store/HISTORY_FILENAME]
            lease=HistoryOwnerLease.try_acquire(store)
            assert lease is not None
            lease.close()
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)
    print("CENTRAL_MANAGED_HISTORY_LAN_FIXTURE=verified_https_restart_sqlite_pass")


def test_lan_https_same_port_rebind_without_concurrent_listener(tmp_path):
    import http.client
    import socket
    from contextlib import closing
    from czjLLM.job_manager.central_dashboard import DashboardServer
    from czjLLM.job_manager.central_lan_tls import LanMonitorTLS
    tls=LanMonitorTLS("127.0.0.1",tmp_path/"pki-rebind")
    runtime=tmp_path/"runtime"
    with DashboardServer(runtime,0,tls=tls) as first:
        port=first.server_port
        assert first.socket.getsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR)==1
        if hasattr(socket,"SO_REUSEPORT"):
            assert first.socket.getsockopt(socket.SOL_SOCKET,socket.SO_REUSEPORT)==0
        first.start_managed()
        try:
            # An active listener is exclusive even with address reuse.
            with closing(socket.socket()) as rival:
                rival.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
                with pytest.raises(OSError):
                    rival.bind(("127.0.0.1",port))
            context=ssl.create_default_context(cafile=str(tls.directory/"identity-v1"/"ca.pem"))
            with closing(http.client.HTTPSConnection("127.0.0.1",port,context=context,timeout=5)) as conn:
                conn.request("GET","/")
                res=conn.getresponse()
                assert res.status==200
                res.read()
        finally:
            first.close_managed()
    with DashboardServer(runtime,port,tls=tls) as second:
        assert second.server_port==port and second.access!=first.access
    with DashboardServer(runtime,0) as legacy:
        assert legacy.socket.getsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR)==0

def test_lan_independent_listener_and_advertised_identity(tmp_path):
    """Actual TLS listener, separate IP SAN/Host and bind; no Docker NAT claim."""
    import http.client
    import socket
    from czjLLM.job_manager.central_lan_tls import LanMonitorTLS, lan_from_environment
    from czjLLM.job_manager.central_managed_config import registry_config_digest, lan_managed_from_environment
    from czjLLM.job_manager.central_dashboard import DashboardServer
    from czjLLM.cli_tools.central_lan_diagnostics import _tls_probe
    host = "192.168.254.254"
    root = tmp_path / "pki"
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    env = {"GLM_WEB_REMOTE":"lan", "GLM_WEB_HOST":host, "GLM_WEB_BIND":"0.0.0.0"}
    tls = lan_from_environment(env, runtime, str(root))
    assert tls.host == host and tls.bind_host == "0.0.0.0"
    legacy = LanMonitorTLS(host, root)
    assert registry_config_digest(tls, 9010) != registry_config_digest(legacy, 9010)
    assert registry_config_digest(legacy, 9010) == registry_config_digest(LanMonitorTLS(host, root, host), 9010)
    for bad in ("8.8.8.8", "::", "", "example.invalid"):
        with pytest.raises(ValueError):
            LanMonitorTLS(host, root, bad)
    with pytest.raises(ValueError):
        LanMonitorTLS("0.0.0.0", root)
    with pytest.raises(ValueError):
        LanMonitorTLS("127.0.0.1", root, "0.0.0.0")
    with pytest.raises(ValueError):
        lan_managed_from_environment({"GLM_WEB_BIND":"0.0.0.0"}, runtime)
    with DashboardServer(runtime, 0, tls=tls, snapshot_provider=lambda: ()) as server:
        try:
            server.start_managed()
            port = server.server_port
            assert server.server_address[0] == "0.0.0.0"
            assert server.origin == f"https://{host}:{port}"
            assert server.authorities == (f"{host}:{port}",)
            assert _tls_probe(tls, port) == "verified_api_denied"
            context = ssl.create_default_context(cafile=str(root/"identity-v1"/"ca.pem"))
            for headers in ({"Host":f"127.0.0.1:{port}"}, {"Origin":"https://example.invalid"}):
                conn = http.client.HTTPSConnection(host, port, timeout=3, context=context)
                conn._create_connection = lambda address, *a, **kw: socket.create_connection(("127.0.0.1", address[1]), *a, **kw)
                try:
                    conn.request("GET", "/api/runs", headers=headers)
                    assert conn.getresponse().status == 403
                finally:
                    conn.close()
        finally:
            server.close_managed()


def test_lan_portable_deployment_identity(tmp_path, monkeypatch):
    from czjLLM.job_manager.central_lan_tls import lan_from_environment
    from czjLLM.job_manager.central_managed_config import lan_managed_from_environment
    from czjLLM.job_manager import central_lan_identity as identity
    from czjLLM.job_manager.central_pki import PKIUnavailable
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    env = {"GLM_WEB_REMOTE":"lan"}
    root, runtime = tmp_path/"pki", tmp_path/"run"
    assert lan_from_environment(env, runtime, root).host == "127.0.0.1"
    host_file = tmp_path/".glm-central-lan-host"
    host_file.write_text("192.168.254.254\n", encoding="ascii")
    host_file.chmod(0o600)
    cfg = lan_from_environment(env, runtime, root)
    assert cfg.host == "192.168.254.254" and cfg.bind_host == "0.0.0.0"
    assert lan_from_environment({**env,"GLM_WEB_HOST":"auto"}, runtime, root) == cfg
    assert lan_from_environment({**env,"GLM_WEB_HOST":"127.0.0.1"}, runtime, root).host == "127.0.0.1"
    with pytest.raises(ValueError):
        lan_from_environment({**env,"GLM_WEB_HOST":"192.168.1.1","GLM_CENTRAL_LAN_HOST_FILE":str(host_file)}, runtime, root)
    with pytest.raises(ValueError):
        lan_managed_from_environment({"GLM_CENTRAL_LAN_HOST_FILE":str(host_file)}, runtime)
    host_file.chmod(0o666)
    with pytest.raises(ValueError):
        lan_from_environment(env, runtime, root)
    host_file.chmod(0o600)
    for bad in ("8.8.8.8", "0.0.0.0", "127.0.0.1", "192.168.1.1\nextra"):
        host_file.write_text(bad, encoding="ascii")
        with pytest.raises(ValueError):
            lan_from_environment(env, runtime, root)
    host_file.unlink()
    target = tmp_path/"target"
    target.write_text("192.168.1.1\n", encoding="ascii")
    host_file.symlink_to(target)
    with pytest.raises((OSError, ValueError, PKIUnavailable)):
        lan_from_environment(env, runtime, root)
    host_file.unlink()
    assert not root.exists()
    assert not runtime.exists()
    # Model namespace enumeration without assuming the runner is bare metal.
    real_exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda self: False if str(self) in ("/.dockerenv","/run/.containerenv") else real_exists(self))
    monkeypatch.setattr(identity, "native_private_addresses", lambda: ("192.168.1.9",))
    cfg = lan_from_environment({**env,"GLM_WEB_HOST":"auto"}, runtime, root)
    assert cfg.host == cfg.bind_host == "192.168.1.9"
    monkeypatch.setattr(identity, "native_private_addresses", lambda: ("192.168.1.9","172.17.0.1"))
    with pytest.raises(ValueError):
        lan_from_environment({**env,"GLM_WEB_HOST":"auto"}, runtime, root)
    monkeypatch.setattr(Path, "exists", lambda self: True if str(self)=="/.dockerenv" else real_exists(self))
    with pytest.raises(ValueError):
        lan_from_environment({**env,"GLM_WEB_HOST":"auto"}, runtime, root)


def test_lan_startup_receipt_safe_and_bounded(tmp_path, monkeypatch, capfd):
    from czjLLM.job_manager import central_lan_startup as startup
    from czjLLM.job_manager import central_runtime_monitor as monitor
    from czjLLM.job_manager.central_lan_tls import LanMonitorTLS
    from czjLLM.job_manager.central_history_config import managed_config_digest
    cfg = LanMonitorTLS("192.168.254.254", tmp_path/"pki", "0.0.0.0")
    runtime = tmp_path/"run"
    monkeypatch.setattr(startup, "_local_bind", lambda _: False)
    assert startup.observe_lan_startup(runtime, cfg, 9010, None, None) == "namespace_bind_unavailable"
    monkeypatch.setattr(startup, "_local_bind", lambda _: True)
    monkeypatch.setattr(startup, "probe_service", lambda _: False)
    assert startup.observe_lan_startup(runtime, cfg, 9010, None, None) == "registry_unavailable"
    monkeypatch.setattr(startup, "probe_service", lambda _: True)
    monkeypatch.setattr(startup, "query_registry_config", lambda _: "0"*64)
    assert startup.observe_lan_startup(runtime, cfg, 9010, None, None) == "configuration_mismatch"
    monkeypatch.setattr(startup, "query_registry_config", lambda _: managed_config_digest(cfg, 9010))
    assert startup.observe_lan_startup(runtime, cfg, 9010, None, None) == "registration_unconfirmed"
    monkeypatch.setattr(startup, "_tls_probe", lambda *_: "https_unavailable")
    assert startup.observe_lan_startup(runtime, cfg, 9010, None, "accepted") == "https_unverified"
    monkeypatch.setattr(startup, "_tls_probe", lambda *_: "verified_api_denied")
    assert startup.observe_lan_startup(runtime, cfg, 9010, None, "accepted") == "local_https_verified"
    startup.emit_lan_notice("local_https_verified", cfg, 9010)
    out = capfd.readouterr().err
    assert "https://192.168.254.254:9010/" in out and "external reachability not verified" in out
    assert str(tmp_path) not in out and "Bearer" not in out
    reporter = monitor.CentralRuntimeMonitor(runtime, dashboard_port=9010, operator_registry=cfg)
    values = iter(("registry_unavailable", "registry_unavailable", "local_https_verified"))
    calls = []
    def observed(*args):
        calls.append(True)
        return next(values)
    monkeypatch.setattr(monitor, "observe_lan_startup", observed)
    clock = [10.0]
    monkeypatch.setattr(monitor.time, "monotonic", lambda: clock[0])
    reporter._observe_lan_startup()
    reporter._observe_lan_startup()
    clock[0] += 31
    reporter._observe_lan_startup()
    clock[0] += 31
    reporter._observe_lan_startup()
    clock[0] += 31
    reporter._observe_lan_startup()
    assert len(calls) == 3
    out = capfd.readouterr().err
    assert out.count("registry_unavailable") == 1 and out.count("local_https_verified") == 1
    assert not runtime.exists() and not cfg.directory.exists()



def test_native_lan_auto_enumerates_secondary_ipv4(monkeypatch):
    import json
    from types import SimpleNamespace
    from czjLLM.job_manager import central_lan_identity as identity
    monkeypatch.setattr(identity.shutil, "which", lambda *_a, **_kw: "/usr/sbin/ip")
    records = [{"addr_info":[{"family":"inet","local":"127.0.0.1"}]},
               {"addr_info":[{"family":"inet","local":"192.168.1.9"},
                             {"family":"inet","local":"192.168.1.10","secondary":True}]}]
    def result(*args, **kwargs):
        assert args[0] == ["/usr/sbin/ip","-j","-4","address","show"]
        return SimpleNamespace(stdout=json.dumps(records).encode("ascii"))
    monkeypatch.setattr(identity.subprocess, "run", result)
    assert identity.native_private_addresses() == ("192.168.1.10","192.168.1.9")
    records[1]["addr_info"][0]["local"] = "8.8.8.8"
    assert identity.native_private_addresses() == ("192.168.1.10",)
    records[1]["addr_info"][0].pop("local")
    with pytest.raises(ValueError):
        identity.native_private_addresses()
    monkeypatch.setattr(identity.shutil, "which", lambda *_a, **_kw: None)
    with pytest.raises(ValueError):
        identity.native_private_addresses()


def test_lan_startup_slow_probe_does_not_block_terminal_registration(tmp_path, monkeypatch):
    import threading
    from types import SimpleNamespace
    from czjLLM.job_manager import central_runtime_monitor as monitor
    from czjLLM.job_manager.central_lan_tls import LanMonitorTLS
    probe_entered, release_probe, terminal_seen = threading.Event(), threading.Event(), threading.Event()
    cfg = LanMonitorTLS("192.168.254.254", tmp_path/"pki", "0.0.0.0")
    runtime = tmp_path/"run"
    def publish(_runtime, _run_id, _generation, observation, **_kw):
        if observation.state == "completed":
            terminal_seen.set()
        return "accepted"
    def blocked_probe(*args):
        probe_entered.set()
        release_probe.wait(10)
        return "local_https_verified"
    monkeypatch.setattr(monitor, "publish_reconnecting", publish)
    monkeypatch.setattr(monitor, "observe_lan_startup", blocked_probe)
    reporter = monitor.CentralRuntimeMonitor(runtime, interval=.05, dashboard_port=9010,
                                             operator_registry=cfg)
    bars = SimpleNamespace(total=2, n=2)
    try:
        reporter.start(bars, bars)
        assert probe_entered.wait(3)
        reporter.finish("completed")
        assert terminal_seen.is_set()
        assert not release_probe.is_set()
    finally:
        reporter.close()
        release_probe.set()
        if reporter._lan_notice_thread is not None:
            reporter._lan_notice_thread.join(timeout=3)


def test_lan_invalid_configuration_notice_is_not_compute_thread(monkeypatch):
    import threading
    from czjLLM.job_manager import central_runtime_monitor as monitor
    entered, release = threading.Event(), threading.Event()
    def invalid(*args):
        raise ValueError("private test detail")
    def notice(status, *_args):
        assert status == "configuration_rejected"
        assert threading.current_thread() is not threading.main_thread()
        entered.set()
        release.wait(5)
    monkeypatch.setenv("GLM_UI_MODE", "central")
    monkeypatch.setenv("GLM_WEB_REMOTE", "lan")
    monkeypatch.setattr(monitor, "lan_managed_from_environment", invalid)
    monkeypatch.setattr(monitor, "emit_lan_notice", notice)
    try:
        assert monitor.CentralRuntimeMonitor.from_environment() is None
        assert entered.wait(3)
    finally:
        release.set()


def test_lan_notice_full_stderr_pipe_does_not_block_or_abort(tmp_path):
    """Real subprocess, full stderr pipe held undrained through process exit."""
    import fcntl
    import os
    import subprocess
    import sys
    import textwrap
    reader, writer = os.pipe()
    original_flags = fcntl.fcntl(writer, fcntl.F_GETFL)
    child = None
    try:
        # Fill before launch and restore original blocking mode. Child must
        # not change flags shared with the parent or need the pipe drained.
        os.set_blocking(writer, False)
        while True:
            try:
                os.write(writer, b"x" * 4096)
            except BlockingIOError:
                break
        os.set_blocking(writer, True)
        code = textwrap.dedent("""
            import threading
            from czjLLM.job_manager.central_lan_startup import emit_lan_notice
            from types import SimpleNamespace
            cfg = SimpleNamespace(host="192.168.254.254")
            worker = threading.Thread(target=lambda: (
                emit_lan_notice("configuration_rejected"),
                emit_lan_notice("local_https_verified", cfg, 9010)
            ), daemon=True)
            worker.start()
            worker.join(timeout=2)
            assert not worker.is_alive()
        """)
        child = subprocess.Popen([sys.executable, "-c", code],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=writer)
        assert child.wait(timeout=8) == 0
        assert fcntl.fcntl(writer, fcntl.F_GETFL) == original_flags
    finally:
        if child is not None and child.poll() is None:
            child.kill()
            child.wait(timeout=5)
        os.close(writer)
        os.close(reader)


def test_lan_host_provision_detect_and_install(tmp_path, monkeypatch):
    from czjLLM.cli_tools import central_lan_host_identity as provision
    from czjLLM.job_manager.central_lan_identity import read_deployment_host
    real_exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda self: False if str(self) in ("/.dockerenv","/run/.containerenv") else real_exists(self))
    routes = [{"dev":"eth0"}]
    records = [{"ifname":"eth0","addr_info":[{"family":"inet","local":"192.168.254.254"}]}]
    def ip(*args):
        if args == ("route","show","default"):
            return routes
        assert args == ("address","show","dev","eth0")
        return records
    monkeypatch.setattr(provision, "_ip_json", ip)
    address = provision.detect_host_address()
    assert address == "192.168.254.254"
    routes.append({"dev":"eth1"})
    with pytest.raises(ValueError):
        provision.detect_host_address()
    assert provision.detect_host_address("eth0") == address
    records[0]["addr_info"].append({"family":"inet","local":"192.168.254.253","secondary":True})
    with pytest.raises(ValueError):
        provision.detect_host_address("eth0")
    root = tmp_path/"home"
    root.mkdir(mode=0o700)
    path = root/".glm-central-lan-host"
    assert provision.install_host_address((address+"\n").encode("ascii"), root) == "installed"
    assert path.stat().st_mode & 0o777 == 0o600
    assert read_deployment_host(path) == address
    before = path.read_bytes()
    assert provision.install_host_address(before, root) == "unchanged"
    for raw in (b"192.168.254.253\n", b"8.8.8.8\n", b"0.0.0.0\n", b"192.168.1.1\nextra"):
        with pytest.raises(ValueError):
            provision.install_host_address(raw, root)
        assert path.read_bytes() == before
    other = tmp_path/"other"
    other.mkdir(mode=0o700)
    (other/".glm-central-lan-host").symlink_to(path)
    with pytest.raises((ValueError, OSError)):
        provision.install_host_address(before, other)
    assert path.read_bytes() == before
    monkeypatch.setattr(Path, "exists", lambda self: True if str(self)=="/.dockerenv" else real_exists(self))
    with pytest.raises(ValueError):
        provision.detect_host_address("eth0")


def test_lan_notice_survives_real_console_stream_wrapper(monkeypatch, capfd):
    import sys
    from czjLLM.job_manager import central_lan_startup as startup
    from czjLLM.job_manager.console_ui import _StdToTqdm

    wrapped = _StdToTqdm(sys.stderr, level="AUTO")
    def forbidden(*args, **kwargs):
        pytest.fail("raw startup notice must not enter buffered wrapper")
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stderr", wrapped)
        patch.setattr(wrapped, "write", forbidden)
        patch.setattr(wrapped, "flush", forbidden)
        startup.emit_lan_notice("registration_unconfirmed")
    out = capfd.readouterr().err
    assert "[GLM Central LAN] registration_unconfirmed:" in out
    assert "Bearer" not in out


def test_browser_sessions_expiry_capacity_generation_and_logout(monkeypatch):
    from czjLLM.job_manager import central_browser_session as session
    clock = [100.0]
    monkeypatch.setattr(session.time, "monotonic", lambda: clock[0])
    store = session.BrowserSessions(ttl=10, capacity=2)
    first, second = store.issue(), store.issue()
    assert first != second and len(first) == len(second) == 43
    assert store.allows(first) and store.allows(second)
    assert not session.BrowserSessions().allows(first)
    assert not store.allows(None) and not store.allows(first + " ")
    assert first.encode() not in store._entries
    assert store.issue() is None and store.allows(first)
    clock[0] = 109.0
    assert store.allows(first)
    assert store.revoke(second) and not store.allows(second)
    assert not store.revoke(second)
    third = store.issue()
    clock[0] = 110.0
    assert not store.allows(first) and store.allows(third)
    assert store.issue() is not None
    store.clear()
    assert not store.allows(third) and not store._entries


def test_browser_sessions_concurrent_capacity_and_no_eviction():
    from concurrent.futures import ThreadPoolExecutor
    from czjLLM.job_manager.central_browser_session import BrowserSessions
    store = BrowserSessions(capacity=8)
    with ThreadPoolExecutor(max_workers=16) as pool:
        tokens = list(pool.map(lambda _: store.issue(), range(64)))
    accepted = [value for value in tokens if value is not None]
    assert len(accepted) == len(set(accepted)) == 8
    assert all(store.allows(value) for value in accepted)
    assert store.issue() is None
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert all(pool.map(store.revoke, accepted))
    assert not any(store.allows(value) for value in accepted)
    assert store.issue() is not None


@pytest.mark.parametrize("kwargs", [
    {"ttl": 0}, {"ttl": 28801}, {"ttl": True},
    {"capacity": 0}, {"capacity": 65}, {"capacity": True},
])
def test_browser_sessions_refuse_unbounded_policy(kwargs):
    from czjLLM.job_manager.central_browser_session import BrowserSessions
    with pytest.raises(ValueError):
        BrowserSessions(**kwargs)


def test_lan_browser_session_https_auth_boundaries(tmp_path):
    """Real TLS/HTTP, distinct connections, no browser or deployment claim."""
    import http.client
    from czjLLM.job_manager.central_dashboard import DashboardServer, lan_from_environment
    from czjLLM.job_manager.central_browser_session import BrowserSessions

    runtime, root = tmp_path/"run", tmp_path/"pki"
    tls = lan_from_environment({"GLM_WEB_REMOTE":"lan", "GLM_WEB_HOST":"127.0.0.1"},
                               runtime, root)
    snap = lambda: {"schema":1, "runs":[]}
    with DashboardServer(runtime, 0, tls=tls, snapshot_provider=snap) as server:
        try:
            server._browser_sessions = BrowserSessions(capacity=2)
            server.start_managed()
            ctx = ssl.create_default_context(cafile=str(root/"identity-v1"/"ca.pem"))
            def request(method, path, headers=None, duplicate=None):
                conn = http.client.HTTPSConnection("127.0.0.1", server.server_port,
                                                   context=ctx, timeout=5)
                try:
                    conn.putrequest(method, path, skip_host=True)
                    hdr = {"Host":server.authorities[0], **(headers or {})}
                    for key, value in hdr.items():
                        conn.putheader(key, value)
                    if duplicate:
                        conn.putheader(*duplicate)
                    conn.endheaders()
                    res = conn.getresponse()
                    return res.status, res.getheader("Set-Cookie"), res.read()
                finally:
                    conn.close()
            origin = {"Origin":server.origin, "Sec-Fetch-Site":"same-origin"}
            bearer = {"Authorization":"Bearer "+server.access}
            login = {**origin, **bearer}
            assert request("GET", "/api/runs", bearer)[0] == 200
            assert request("POST", "/api/auth/login", bearer)[0] == 403
            assert request("POST", "/api/auth/login", origin)[0] == 401
            assert request("POST", "/api/auth/login", {**login, "Origin":"https://other.invalid"})[0] == 403
            assert request("POST", "/api/auth/login", {**login, "Host":"other.invalid"})[0] == 403
            assert request("POST", "/api/auth/login", {**login, "Sec-Fetch-Site":"same-site"})[0] == 403
            assert request("POST", "/api/auth/login", {**login, "Content-Length":"1"})[0] == 403
            assert request("POST", "/api/auth/login", login, duplicate=("Authorization", bearer["Authorization"]))[0] == 401
            status, cookie, body = request("POST", "/api/auth/login", login)
            assert status == 204 and body == b""
            assert cookie.endswith("; Path=/; Secure; HttpOnly; SameSite=Strict")
            assert cookie.startswith("__Host-glm-central-session-")
            assert server.access not in cookie and "Domain=" not in cookie
            assert "Max-Age=" not in cookie and "Expires=" not in cookie
            pair = cookie.split(";", 1)[0]
            browser = {"Cookie":pair, "Sec-Fetch-Site":"same-origin"}
            assert request("GET", "/api/runs", browser)[0] == 200
            assert request("GET", "/api/runs", browser)[0] == 200
            assert request("GET", "/api/runs", {"Cookie":pair})[0] == 401
            assert request("GET", "/api/runs", {**browser, "Sec-Fetch-Site":"same-site"})[0] == 403
            assert request("GET", "/api/runs", {**browser, **bearer})[0] == 401
            assert request("GET", "/api/runs", {**browser, "Cookie":pair+"; "+pair})[0] == 401
            assert request("GET", "/api/runs", browser, duplicate=("Cookie", pair))[0] == 401
            assert request("POST", "/api/runs", {**origin, **browser})[0] == 405
            assert request("POST", "/api/auth/logout", browser)[0] == 403
            assert request("POST", "/api/auth/logout", {**origin, **browser, **bearer})[0] == 400
            status, rotated, _ = request("POST", "/api/auth/login", {**login, "Cookie":pair})
            assert status == 204 and rotated != cookie
            assert request("GET", "/api/runs", browser)[0] == 401
            rotated_pair = rotated.split(";", 1)[0]
            browser = {"Cookie":rotated_pair, "Sec-Fetch-Site":"same-origin"}
            assert request("GET", "/api/runs", browser)[0] == 200
            status, other_cookie, _ = request("POST", "/api/auth/login", login)
            assert status == 204
            other = {"Cookie":other_cookie.split(";",1)[0], "Sec-Fetch-Site":"same-origin"}
            assert request("POST", "/api/auth/login", login)[0] == 503
            # Full capacity allows only the presented valid session's own
            # rotation; the other browser remains authorized.
            status, full_rotated, _ = request("POST", "/api/auth/login", {**login, "Cookie":rotated_pair})
            assert status == 204 and full_rotated != rotated
            assert request("GET", "/api/runs", browser)[0] == 401
            assert request("GET", "/api/runs", other)[0] == 200
            rotated_pair = full_rotated.split(";",1)[0]
            browser = {"Cookie":rotated_pair,"Sec-Fetch-Site":"same-origin"}
            assert request("POST", "/api/auth/login", login)[0] == 503
            assert request("GET", "/api/runs", browser)[0] == 200
            # Large but bounded unrelated host cookies do not block valid
            # credentials; malformed and ambiguous target values never auth.
            large = "sibling="+"a"*8200+"; "+rotated_pair
            assert request("GET", "/api/runs", {**browser,"Cookie":large})[0] == 200
            name = server.browser_cookie_name
            for malformed in (name+"=corrupt",name+"=",rotated_pair+"; "+other["Cookie"],
                              "sibling="+"a"*33000+"; "+rotated_pair):
                hdr = {"Cookie":malformed}
                assert request("GET","/api/runs",{**origin,**hdr})[0] == 401
                assert request("POST","/api/auth/login",{**origin,**hdr})[:2] == (401,None)
                assert request("POST","/api/auth/logout",{**origin,**hdr,**bearer})[:2] == (400,None)
                for method_path, credentials in (("/api/auth/login",login),("/api/auth/logout",origin)):
                    status, recovery, _ = request("POST",method_path,{**credentials,**hdr})
                    assert status == 409
                    assert recovery == name+"=; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=0"
                assert request("GET","/api/runs",browser)[0] == 200
                assert request("GET","/api/runs",other)[0] == 200
            # A large sibling header is also allowed during authenticated
            # replacement at capacity, and logout clears only the GLM cookie.
            status, again, _ = request("POST","/api/auth/login",{**login,"Cookie":large})
            assert status == 204
            assert request("GET","/api/runs",browser)[0] == 401
            rotated_pair = again.split(";",1)[0]
            browser = {"Cookie":rotated_pair,"Sec-Fetch-Site":"same-origin"}
            status, cleared, body = request("POST", "/api/auth/logout", {**origin, **browser})
            assert status == 204 and body == b"" and cleared.endswith("; Max-Age=0")
            assert request("GET", "/api/runs", browser)[0] == 401
            assert request("GET", "/api/runs", bearer)[0] == 200
        finally:
            server.close_managed()
    with DashboardServer(runtime, 0, tls=tls, snapshot_provider=snap) as second:
        try:
            second.start_managed()
            conn = http.client.HTTPSConnection("127.0.0.1", second.server_port,
                                               context=ctx, timeout=5)
            # Try the old opaque value with this generation's name, so denial
            # proves generation isolation rather than only cookie-name scope.
            try:
                conn.request("GET", "/api/runs", headers={
                    "Cookie":second.browser_cookie_name+"="+rotated_pair.split("=", 1)[1],
                    "Sec-Fetch-Site":"same-origin"})
                assert conn.getresponse().status == 401
            finally:
                conn.close()
        finally:
            second.close_managed()
    with DashboardServer(runtime, 0, snapshot_provider=snap) as local:
        try:
            local.start_managed()
            conn = http.client.HTTPConnection("127.0.0.1", local.server_port, timeout=5)
            try:
                conn.request("POST", "/api/auth/login", headers={"Authorization":"Bearer "+local.access})
                assert conn.getresponse().status == 405
            finally:
                conn.close()
        finally:
            local.close_managed()


@pytest.mark.parametrize("history,health", [(False,False),(True,False),(True,True),(False,True)])
def test_lan_session_asset_composition(history, health):
    from czjLLM.job_manager.central_dashboard_assets import LAN_HTML, LAN_CSS, LAN_JS, JS
    from czjLLM.job_manager.central_history_dashboard_assets import history_assets
    from czjLLM.job_manager.central_history_health_assets import history_health_assets
    from czjLLM.job_manager.central_session_dashboard_assets import session_assets
    assets = LAN_HTML, LAN_CSS, LAN_JS
    if history:
        assets = history_assets(*assets)
    if health:
        assets = history_health_assets(*assets)
    html, css, script = session_assets(*assets)
    assert html.count('id="lan-logout"') == 1
    assert 'id="lan-access"' in html and 'type="password"' in html
    assert 'history.replaceState(null,"",location.pathname)' in script
    assert 'authPost("/api/auth/login",value)' in script
    assert 'authPost("/api/auth/logout")' in script
    assert script.count('async function refresh(){') == 1
    assert script.count('function requestAccess(message){') == 1
    assert 'initialCode="";refresh();' in script
    assert 'sessionRequest===controller' in script and 'sessionEpoch' in script
    assert 'if(!pageActive||authBusy||logoutPending||loginUncertain||sessionRequest!==null)return;' in script
    assert 'if(logoutPending||loginUncertain){' in script
    assert 'if(result===204){logoutPending=false;loginUncertain=false;refresh();}' in script
    assert script.count('if(!pageActive||epoch!==sessionEpoch){staleAuthResult();return;}') == 2
    assert 'document.addEventListener("visibilitychange"' in script
    assert 'logoutPending=false;beginLogin(value)' not in script
    assert script.count('await sessionRead(') == 5 + int(history) + int(health)
    assert script.count('await fetch(') == 2
    assert 'credentials:"omit"' not in script
    assert 'Authorization:"Bearer "+key' not in script and '.test(key)' not in script
    assert 'localStorage' not in script and 'sessionStorage' not in script
    assert 'credentials:"same-origin"' in script
    if history:
        assert 'if(historyPanel.hidden||!sessionReady)return;' in script
        assert 'resetHistoryPanel();' in script and 'revealHistoryPanel();' in script
    if health:
        assert 'if(healthPanel.hidden||!sessionReady)return;' in script
        assert 'resetHistoryHealth();' in script and 'revealHistoryHealth();' in script
    assert 'credentials:"omit"' in JS and 'lan-logout' not in JS


def test_browser_session_atomic_rotation_preserves_other_sessions(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from czjLLM.job_manager import central_browser_session as session
    store = session.BrowserSessions(capacity=2)
    old, other = store.issue(), store.issue()
    # Collision must not revoke old or the unrelated active entry.
    with monkeypatch.context() as patch:
        patch.setattr(session.secrets, "token_urlsafe", lambda _: other)
        assert store.issue(replace=old) is None
    assert store.allows(old) and store.allows(other)
    assert store.issue(replace="A"*43 if old!="A"*43 and other!="A"*43 else "B"*43) is None
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: store.issue(replace=old),range(16)))
    accepted = [x for x in results if x is not None]
    assert len(accepted)==1
    assert not store.allows(old) and store.allows(accepted[0]) and store.allows(other)
    assert len(store._entries)==2 and store.issue() is None


def test_lan_header_deadline_allows_following_authenticated_logout(tmp_path):
    """Owned loopback TLS fixture: incomplete headers cannot monopolize admission."""
    import http.client
    from contextlib import closing
    import socket
    import threading
    import time
    from czjLLM.job_manager.central_dashboard import DashboardServer, lan_from_environment
    runtime, root = tmp_path/"run", tmp_path/"pki"
    tls = lan_from_environment({"GLM_WEB_REMOTE":"lan","GLM_WEB_HOST":"127.0.0.1"},
                               runtime, root)
    with DashboardServer(runtime,0,tls=tls,
                         snapshot_provider=lambda:{"schema":1,"runs":[]}) as server:
        started, stop = threading.Event(), threading.Event()
        errors = []
        worker = None
        try:
            server.start_managed()
            context = ssl.create_default_context(cafile=str(root/"identity-v1"/"ca.pem"))
            origin = {"Origin":server.origin,"Sec-Fetch-Site":"same-origin"}
            def request(method,path,headers):
                with closing(http.client.HTTPSConnection("127.0.0.1",server.server_port,
                                                  context=context,timeout=5)) as conn:
                    conn.request(method,path,headers=headers)
                    response=conn.getresponse()
                    result=response.status,response.getheader("Set-Cookie")
                    response.read()
                    return result
            status, cookie = request("POST","/api/auth/login",
                                     {**origin,"Authorization":"Bearer "+server.access})
            assert status==204 and cookie
            browser = {"Cookie":cookie.split(";",1)[0],"Sec-Fetch-Site":"same-origin"}
            assert request("GET","/api/runs",browser)[0]==200

            def incomplete_request():
                try:
                    with socket.create_connection(("127.0.0.1",server.server_port),timeout=3) as raw:
                        with context.wrap_socket(raw,server_hostname="127.0.0.1") as peer:
                            peer.sendall(b"GET / HTTP/1.1\r\n")
                            started.set()
                            # Keep a bounded owned connection progressing more
                            # frequently than the inactivity timeout; never
                            # finish the header block.
                            for _ in range(24):
                                if stop.wait(0.2):
                                    return
                                try:
                                    peer.sendall(b"X-Fixture: pending\r\n")
                                except OSError:
                                    return
                except OSError:
                    if not started.is_set():
                        errors.append("fixture connection failed")
                        started.set()
            worker=threading.Thread(target=incomplete_request,daemon=True)
            worker.start()
            assert started.wait(3) and not errors
            before=time.monotonic()
            status, cleared=request("POST","/api/auth/logout",{**origin,**browser})
            elapsed=time.monotonic()-before
            assert status==204 and cleared.endswith("; Max-Age=0")
            assert elapsed<4.5, "following authenticated request exceeded admission budget"
            assert request("GET","/api/runs",browser)[0]==401
            print("CENTRAL_LAN_HEADER_DEADLINE=bounded_following_logout_pass",flush=True)
        finally:
            stop.set()
            if worker is not None:
                worker.join(timeout=5)
            server.close_managed()


def test_lan_session_unknown_methods_have_safe_error_headers(tmp_path):
    """Real trusted HTTPS, no version/request echo or auth cookie on errors."""
    import http.client
    from contextlib import closing
    from czjLLM.job_manager.central_dashboard import DashboardServer, lan_from_environment

    runtime, root = tmp_path/"run", tmp_path/"pki"
    cfg = lan_from_environment({"GLM_WEB_REMOTE":"lan","GLM_WEB_HOST":"127.0.0.1"},
                               runtime, root)
    with DashboardServer(runtime, 0, tls=cfg,
                         snapshot_provider=lambda: {"schema":1,"runs":[]}) as server:
        try:
            server.start_managed()
            ctx = ssl.create_default_context(cafile=str(root/"identity-v1"/"ca.pem"))
            for method, status in (("TRACE",501),("CONNECT",501),
                                   ("GLMFIXTUREUNKNOWN",501),("OPTIONS",405),("GET",401)):
                with closing(http.client.HTTPSConnection("127.0.0.1", server.server_port,
                                                         context=ctx, timeout=5)) as conn:
                    conn.request(method, "/api/runs")
                    res = conn.getresponse()
                    assert res.status == status
                    assert res.getheader("Server") == "GLM-Central"
                    assert res.getheader("Cache-Control") == "no-store"
                    assert res.getheader("X-Frame-Options") == "DENY"
                    assert res.getheader("X-Content-Type-Options") == "nosniff"
                    assert res.getheader("Referrer-Policy") == "no-referrer"
                    assert "default-src 'none'" in res.getheader("Content-Security-Policy")
                    assert res.getheader("Set-Cookie") is None
                    assert res.getheader("Access-Control-Allow-Origin") is None
                    body = res.read()
                    if status == 501:
                        assert body == b"request rejected"
        finally:
            server.close_managed()


def test_lan_session_all_protected_read_routes(tmp_path):
    """Real HTTPS admission for every registered read route; owned providers."""
    import http.client
    import sqlite3
    import time
    from contextlib import closing
    from czjLLM.job_manager.central_dashboard import DashboardServer, lan_from_environment
    from czjLLM.job_manager.central_history_health import HistoryHealth
    from czjLLM.job_manager.central_history_writer import DisposableHistoryWriter
    from czjLLM.job_manager.central_history_path import HISTORY_FILENAME
    from czjLLM.job_manager.central_terminal_history_store import initialize_disposable_history_v2
    from czjLLM.job_manager.central_run_registry import RunRegistry, RunObservation

    runtime, root = tmp_path/"run", tmp_path/"pki"
    history = tmp_path/"history"
    history.mkdir(mode=0o700)
    db = history/HISTORY_FILENAME
    with closing(sqlite3.connect(db)) as connection:
        assert initialize_disposable_history_v2(connection) == "initialized"
    db.chmod(0o600)
    cfg = lan_from_environment({"GLM_WEB_REMOTE":"lan","GLM_WEB_HOST":"127.0.0.1"},
                               runtime, root)
    rid = "1"*32
    reg = RunRegistry()
    assert reg.publish(rid,"2"*32,RunObservation(1,2,1,0),register=True) == "accepted"
    observed = []
    def provider(run_id):
        observed.append(run_id)
        return {"status":"observed"}
    writer = DisposableHistoryWriter(history,version=2,enable_queries=True)
    try:
        with DashboardServer(runtime,0,tls=cfg,snapshot_provider=reg.snapshot,
                             diagnostic_provider=provider,comparison_provider=provider,
                             quality_provider=provider,worker_activity_provider=provider,
                             _history_writer=writer,_history_health=HistoryHealth("existing_v2")) as server:
            try:
                server.start_managed()
                ctx = ssl.create_default_context(cafile=str(root/"identity-v1"/"ca.pem"))
                def request(path, headers=None, method="GET"):
                    with closing(http.client.HTTPSConnection("127.0.0.1",server.server_port,
                                                             context=ctx,timeout=5)) as conn:
                        conn.request(method,path,headers=headers or {})
                        res=conn.getresponse()
                        status,cookie=res.status,res.getheader("Set-Cookie")
                        body=res.read()
                        if path.startswith("/api/history") and status==503:
                            # Only the documented transient rate-limit or
                            # contention response may be retried.
                            assert body==b'{"status":"busy"}'
                        return status,cookie
                origin={"Origin":server.origin,"Sec-Fetch-Site":"same-origin"}
                bearer={"Authorization":"Bearer "+server.access}
                status,cookie=request("/api/auth/login",{**origin,**bearer},"POST")
                assert status==204 and cookie
                browser={"Cookie":cookie.split(";",1)[0],"Sec-Fetch-Site":"same-origin"}
                routes=["/api/runs","/api/runs/"+rid,
                        *("/api/runs/"+rid+"/"+suffix for suffix in
                          ("diagnostics","comparison","quality","worker-activity")),
                        "/api/history","/api/history/"+rid,"/api/history-health"]
                for route in routes:
                    before=len(observed)
                    for denied in ({},{"Cookie":browser["Cookie"]},
                                   {**browser,**bearer},
                                   {**browser,"Cookie":server.browser_cookie_name+"=invalid"}):
                        assert request(route,denied)[0]==401
                    assert request(route,{**browser,"Sec-Fetch-Site":"cross-site"})[0]==403
                    assert len(observed)==before
                    # History is an actual async SQLite reader: wait for its
                    # bounded ready page, not just an accepted query.
                    for credentials in (browser,bearer):
                        deadline=time.monotonic()+8
                        while True:
                            status,_=request(route,credentials)
                            if status==200:
                                break
                            assert route.startswith("/api/history") and status in (202,503)
                            assert time.monotonic()<deadline
                            time.sleep(.05)
                assert request("/api/auth/logout",{**origin,**browser},"POST")[0]==204
                for route in routes:
                    assert request(route,browser)[0]==401
            finally:
                server.close_managed()
    finally:
        assert writer.close(timeout=5)


def test_lan_session_auth_routes_absent_in_both_mtls_modes(enrollment_store):
    """Real enrolled client cert, verified TLS, manual and registry mTLS."""
    import http.client
    from contextlib import closing
    from czjLLM.job_manager import central_operator_enrollment as enroll
    from czjLLM.job_manager.central_operator_gate import OperatorRegistryTLS
    from czjLLM.job_manager.central_dashboard import DashboardServer
    from czjLLM.job_manager.web_monitor_tls import MonitorTLS

    root,server,ca,work=enrollment_store
    operator=enroll.enroll_operator(root,"operator-1",(work/"device.csr").read_bytes(),
                                    server.ca_sha256,ca.ca_sha256)
    ctx=ssl.create_default_context(cafile=str(server.ca))
    ctx.load_cert_chain(str(operator.certificate),str(work/"device.key"))
    modes=({"tls":MonitorTLS("127.0.0.1",str(server.cert),str(server.key),str(ca.ca))},
           {"operator_registry":OperatorRegistryTLS(str(root),"127.0.0.1",
                                                     server.ca_sha256,ca.ca_sha256)})
    for kwargs in modes:
        with DashboardServer(str(root),0,snapshot_provider=lambda:{"schema":1,"runs":[]},
                             **kwargs) as dash:
            try:
                dash.start_managed()
                assert dash._browser_sessions is None
                def request(path,headers=None,method="GET"):
                    with closing(http.client.HTTPSConnection("127.0.0.1",dash.server_port,
                                                             context=ctx,timeout=5)) as conn:
                        conn.request(method,path,headers=headers or {})
                        res=conn.getresponse()
                        return res.status,res.getheader("Set-Cookie"),res.read()
                origin={"Origin":dash.origin,"Sec-Fetch-Site":"same-origin"}
                bearer={"Authorization":"Bearer "+dash.access}
                for route in ("/api/auth/login","/api/auth/logout"):
                    assert request(route,{**origin,**bearer},"POST")[:2]==(405,None)
                assert request("/api/runs",bearer)[0]==200
                assert request("/api/runs",{**origin,"Cookie":"__Host-glm-central-session-0="+"A"*43})[0]==401
                status,_,asset=request("/dashboard.js")
                assert status==200 and b"lan-logout" not in asset and b'credentials:"omit"' in asset
            finally:
                dash.close_managed()


def test_browser_session_close_is_permanent_and_race_safe():
    from concurrent.futures import ThreadPoolExecutor
    from czjLLM.job_manager.central_browser_session import BrowserSessions

    store = BrowserSessions()
    old = store.issue()
    assert old and store.allows(old)
    with ThreadPoolExecutor(max_workers=8) as pool:
        tasks = [pool.submit(store.issue) for _ in range(16)]
        tasks.append(pool.submit(store.close))
        tasks.extend(pool.submit(store.issue) for _ in range(16))
        for task in tasks:
            task.result()
    assert not store.allows(old) and not store._entries
    assert store.issue() is None and store.issue(replace=old) is None
    store.clear()
    store.close()
    assert store.issue() is None


def test_lan_direct_server_close_retires_generation(tmp_path):
    from czjLLM.job_manager.central_dashboard import DashboardServer, lan_from_environment

    runtime, root = tmp_path/"run", tmp_path/"pki"
    cfg = lan_from_environment({"GLM_WEB_REMOTE":"lan","GLM_WEB_HOST":"127.0.0.1"},
                               runtime,root)
    with DashboardServer(runtime,0,tls=cfg) as server:
        store = server._browser_sessions
        token = store.issue()
        assert token and store.allows(token)
    assert not store.allows(token) and store.issue() is None
    server.server_close()
    assert not store._entries
    with DashboardServer(runtime,0,tls=cfg) as fresh:
        assert not fresh._browser_sessions.allows(token)
        assert fresh._browser_sessions.issue() is not None
