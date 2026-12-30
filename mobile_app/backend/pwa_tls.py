"""Create a local development CA and an HTTPS server certificate for the laptop LAN IP."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from ipaddress import ip_address
from pathlib import Path
import argparse
import plistlib
import uuid

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / ".runtime" / "stt_pwa_tls"


def write_key(path: Path, key) -> None:
    path.write_bytes(key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ip", required=True, help="IPv4/IPv6 address shown by ipconfig for the laptop Wi-Fi adapter")
    args = parser.parse_args()
    address = ip_address(args.ip)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    ca_key_path = OUTPUT / "local_ca_key.pem"
    ca_cert_path = OUTPUT / "local_ca.crt"
    server_key_path = OUTPUT / "server_key.pem"
    server_cert_path = OUTPUT / "server.crt"

    if ca_key_path.exists() != ca_cert_path.exists():
        raise SystemExit("CA key/certificate pair is incomplete; preserve files and inspect the TLS directory.")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if not ca_key_path.exists():
        ca_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Graduation Project Local Demo CA")])
        ca_cert = (
            x509.CertificateBuilder()
            .subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=730))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=True,
                crl_sign=True, encipher_only=None, decipher_only=None,
            ), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256())
        )
        write_key(ca_key_path, ca_key)
        ca_cert_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    else:
        ca_key = serialization.load_pem_private_key(ca_key_path.read_bytes(), password=None)
        ca_cert = x509.load_pem_x509_certificate(ca_cert_path.read_bytes())

    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    server_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, str(address))])
    server_cert = (
        x509.CertificateBuilder()
        .subject_name(server_name).issuer_name(ca_cert.subject).public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=397))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(address)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(server_key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.KeyUsage(
            digital_signature=True, content_commitment=False, key_encipherment=True,
            data_encipherment=False, key_agreement=False, key_cert_sign=False,
            crl_sign=False, encipher_only=None, decipher_only=None,
        ), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    write_key(server_key_path, server_key)
    server_cert_path.write_bytes(server_cert.public_bytes(serialization.Encoding.PEM))
    der = ca_cert.public_bytes(serialization.Encoding.DER)
    (OUTPUT / "local_ca.cer").write_bytes(der)
    profile_uuid = str(uuid.uuid4()).upper()
    profile = {
        "PayloadContent": [{
            "PayloadCertificateFileName": "local_ca.cer",
            "PayloadContent": der,
            "PayloadDescription": "CA dùng để tin cậy HTTPS của laptop trong mạng LAN demo.",
            "PayloadDisplayName": "Graduation Project Local Demo CA",
            "PayloadIdentifier": "vn.edu.localdemo.rootca",
            "PayloadType": "com.apple.security.root",
            "PayloadUUID": str(uuid.uuid4()).upper(),
            "PayloadVersion": 1,
        }],
        "PayloadDescription": "Chứng chỉ cục bộ cho bản demo PWA trên Wi-Fi riêng.",
        "PayloadDisplayName": "Local STT PWA Demo",
        "PayloadIdentifier": "vn.edu.localdemo.profile",
        "PayloadOrganization": "Graduation Project Local Demo",
        "PayloadRemovalDisallowed": False,
        "PayloadType": "Configuration",
        "PayloadUUID": profile_uuid,
        "PayloadVersion": 1,
    }
    profile_data = plistlib.dumps(profile, fmt=plistlib.FMT_XML, sort_keys=False)
    (OUTPUT / "local_ca.mobileconfig").write_bytes(profile_data)

    print(f"LAN IP: {address}")
    print(f"CA certificate: {ca_cert_path}")
    print(f"CA download file: {OUTPUT / 'local_ca.cer'}")
    print(f"iPhone install profile: {OUTPUT / 'local_ca.mobileconfig'}")
    print(f"Server certificate: {server_cert_path}")
    print(f"Server key (keep private): {server_key_path}")
    print("CA SHA-256 fingerprint:", sha256(der).hexdigest().upper())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
