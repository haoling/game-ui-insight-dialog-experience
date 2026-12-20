"""神経を HTTPS でも待たせるための証明書。

スマホのブラウザがマイク(や画面を点けたままにする機能)を使えるのは、HTTPS のページか
localhost だけ。リバースプロキシを立てられない人やデバッグ中のために、神経が起動のたびに
自己署名の証明書を作れるようにする(ブラウザは初回に警告を出すので、「詳細」から進む)。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import socket
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

VALID_DAYS = 30


@dataclass(frozen=True)
class Cert:
    certfile: Path
    keyfile: Path
    fingerprint: str
    """SHA-256 の指紋(AA:BB:...)。ブラウザの警告画面の証明書と見比べられる。"""
    names: tuple[str, ...] = ()


def fingerprint(der: bytes) -> str:
    return ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest())


def self_signed(names: Iterable[str], directory: Path | None = None) -> Cert:
    """names(ホスト名かIPアドレス)に使える自己署名の証明書を作り、ファイルに書く。"""
    uniq: list[str] = []
    for n in names:
        if n and n not in uniq:
            uniq.append(n)
    sans: list[x509.GeneralName] = []
    for n in uniq:
        try:
            sans.append(x509.IPAddress(ipaddress.ip_address(n)))
        except ValueError:
            sans.append(x509.DNSName(n))
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "GUIDE nerve (self-signed)")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=VALID_DAYS))
        .add_extension(x509.SubjectAlternativeName(sans), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    d = directory or Path(tempfile.mkdtemp(prefix="guide-tls-"))
    certfile = d / "nerve-cert.pem"
    keyfile = d / "nerve-key.pem"
    certfile.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    keyfile.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return Cert(
        certfile,
        keyfile,
        fingerprint(cert.public_bytes(serialization.Encoding.DER)),
        tuple(uniq),
    )


def local_names(lan: str | None) -> list[str]:
    """このPCを指す名前(localhost・ループバック・同じネットワーク向けのアドレス・PC名)。"""
    names = ["localhost", "127.0.0.1", "::1"]
    if lan:
        names.append(lan)
    host = socket.gethostname()
    if host:
        names.append(host)
        if "." not in host:
            names.append(f"{host}.local")
    return names


def from_files(certfile: str, keyfile: str) -> Cert:
    """自分で用意した証明書(GUIDE_TLS_CERT / GUIDE_TLS_KEY)。"""
    pem = Path(certfile).read_bytes()
    cert = x509.load_pem_x509_certificate(pem)
    return Cert(
        Path(certfile),
        Path(keyfile),
        fingerprint(cert.public_bytes(serialization.Encoding.DER)),
    )
