"""The small certificate authority for node agents. Its key is in the vault, and only the console
process can open it; the process that nodes talk to cannot sign anything."""

from __future__ import annotations

import base64
import datetime as dt
import uuid
from dataclasses import dataclass

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

LISTENER = "fleet-controller"  # the name every agent expects, whatever address it dials
NODE_DAYS = 30
LISTENER_DAYS = 365
SKEW = dt.timedelta(hours=1)  # for nodes whose clock is behind


class BadRequest(ValueError):
    """Not a certificate request this platform signs."""


@dataclass(frozen=True)
class Signed:
    pem: str
    serial: str
    until: dt.datetime


def _name(text: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])


def _pem(cert: x509.Certificate) -> str:
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def new_key() -> tuple[ec.EllipticCurvePrivateKey, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return key, pem.decode()


def new_authority(now: dt.datetime) -> str:
    """Key and certificate in one text, for the vault."""
    key, pem = new_key()
    name = _name("Kesiv Fleet agents")
    usage = x509.KeyUsage(
        digital_signature=False, content_commitment=False, key_encipherment=False,
        data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
        encipher_only=False, decipher_only=False,
    )  # fmt: skip
    public = key.public_key()
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(public)
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - SKEW)
        .not_valid_after(now + dt.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(usage, critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(public), critical=False)
        .sign(key, hashes.SHA256())
    )
    return pem + _pem(cert)


def certificate_of(authority: str) -> str:
    return _pem(x509.load_pem_x509_certificate(authority.encode()))


def fingerprint(pem: str) -> str:
    return x509.load_pem_x509_certificate(pem.encode()).fingerprint(hashes.SHA256()).hex()


def new_request(key: ec.EllipticCurvePrivateKey, name: str) -> str:
    csr = x509.CertificateSigningRequestBuilder().subject_name(_name(name))
    return csr.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode()


def sign_order(authority: str, text: str) -> str:
    """The prefix keeps this apart from certificates, which the same key signs."""
    key = serialization.load_pem_private_key(authority.encode(), None)
    assert isinstance(key, ec.EllipticCurvePrivateKey)
    data = f"kesiv-order-v1\n{text}".encode()
    return base64.b64encode(key.sign(data, ec.ECDSA(hashes.SHA256()))).decode()


def sign(authority: str, csr_pem: str, node: uuid.UUID | None, now: dt.datetime) -> Signed:
    """A certificate for the key in ``csr_pem``. Nothing else in the request is used: a node cannot
    choose its own name. ``node=None`` is the listener's own certificate."""
    try:
        csr = x509.load_pem_x509_csr(csr_pem.encode())
        public = csr.public_key()
        if not isinstance(public, ec.EllipticCurvePublicKey) or public.curve.name != "secp256r1":
            raise BadRequest("the key must be ECDSA P-256")
        if not csr.is_signature_valid:
            raise BadRequest("the request is not signed by its own key")
    except (ValueError, InvalidSignature) as exc:
        raise BadRequest(str(exc)) from exc
    ca = x509.load_pem_x509_certificate(authority.encode())
    ca_key = serialization.load_pem_private_key(authority.encode(), None)
    assert isinstance(ca_key, ec.EllipticCurvePrivateKey)
    name = f"node:{node}" if node else LISTENER
    purpose = ExtendedKeyUsageOID.CLIENT_AUTH if node else ExtendedKeyUsageOID.SERVER_AUTH
    until = now + dt.timedelta(days=NODE_DAYS if node else LISTENER_DAYS)
    serial = x509.random_serial_number()
    usage = x509.KeyUsage(
        digital_signature=True, content_commitment=False, key_encipherment=False,
        data_encipherment=False, key_agreement=False, key_cert_sign=False, crl_sign=False,
        encipher_only=False, decipher_only=False,
    )  # fmt: skip
    alternative = x509.SubjectAlternativeName([x509.DNSName(name.replace(":", "-"))])
    ca_id = x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key())
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name(name))
        .issuer_name(ca.subject)
        .public_key(public)
        .serial_number(serial)
        .not_valid_before(now - SKEW)
        .not_valid_after(until)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(usage, critical=True)
        .add_extension(x509.ExtendedKeyUsage([purpose]), critical=False)
        .add_extension(alternative, critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(public), critical=False)
        .add_extension(ca_id, critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    return Signed(_pem(cert), f"{serial:x}", until)
