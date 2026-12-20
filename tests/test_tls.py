# pyright: basic
"""神経の HTTPS(自己署名の証明書)。"""

from __future__ import annotations

import ssl
from pathlib import Path

import pytest
from cryptography import x509

from guide.__main__ import https_from_env
from guide.tls import from_files, self_signed


def test_self_signed_cert_covers_the_names_and_loads(tmp_path: Path) -> None:
    cert = self_signed(["localhost", "127.0.0.1", "192.168.1.10", "localhost"], tmp_path)
    assert cert.names == ("localhost", "127.0.0.1", "192.168.1.10")
    parsed = x509.load_pem_x509_certificate(cert.certfile.read_bytes())
    san = parsed.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == ["localhost"]
    assert [str(a) for a in san.get_values_for_type(x509.IPAddress)] == [
        "127.0.0.1",
        "192.168.1.10",
    ]
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(cert.certfile, cert.keyfile)  # uvicorn と同じ読み方で読める
    assert from_files(str(cert.certfile), str(cert.keyfile)).fingerprint == cert.fingerprint
    assert len(cert.fingerprint.split(":")) == 32


def test_https_from_env() -> None:
    assert https_from_env("127.0.0.1", 8765, {}) is None
    assert https_from_env("127.0.0.1", 8765, {"GUIDE_HTTPS": "off"}) is None
    got = https_from_env("0.0.0.0", 8765, {"GUIDE_HTTPS": "self-signed"})
    assert got is not None and got[1] == 8766
    assert "localhost" in got[0].names
    got = https_from_env("127.0.0.1", 8765, {"GUIDE_HTTPS": "1", "GUIDE_HTTPS_PORT": "9443"})
    assert got is not None and got[1] == 9443
    with pytest.raises(ValueError):
        https_from_env("127.0.0.1", 8765, {"GUIDE_HTTPS": "letsencrypt"})
