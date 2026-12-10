# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
"""Create a self-signed HTTPS certificate for GreenSight network mode (pilot use only).

    uv run --python 3.12 --with cryptography python server/make_cert.py
    uv run --python 3.12 --with cryptography python server/make_cert.py --ip 192.168.1.50

Writes server.crt (share this with agent computers) and server.key (keep private) into
./certs. The certificate is valid for localhost, 127.0.0.1, this computer's name, its
detected LAN address, and any --ip / --dns values you add. Valid for 90 days.
For production, use a certificate from your organization's CA instead.
"""
import argparse
import datetime
import ipaddress
import os
import socket
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packet is sent; picks the outbound interface
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def main():
    p = argparse.ArgumentParser(description="Create a self-signed certificate for GreenSight network mode")
    p.add_argument("--ip", action="append", default=[], help="Extra IP address the server is reached on")
    p.add_argument("--dns", action="append", default=[], help="Extra host name the server is reached on")
    p.add_argument("--out", default="certs")
    a = p.parse_args()
    out = Path(__file__).resolve().parents[1] / a.out
    out.mkdir(exist_ok=True)
    ips = {"127.0.0.1", *a.ip}
    detected = lan_ip()
    if detected:
        ips.add(detected)
    names = {"localhost", socket.gethostname(), *a.dns}
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "GreenSight IT pilot server")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=90))
            .add_extension(x509.SubjectAlternativeName([*(x509.DNSName(n) for n in sorted(names)),
                                                        *(x509.IPAddress(ipaddress.ip_address(i)) for i in sorted(ips))]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .sign(key, hashes.SHA256()))
    (out / "server.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path = out / "server.key"
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
    print(f"Created {out / 'server.crt'} and {key_path}")
    print("Valid for:", ", ".join(sorted(names) + sorted(ips)))
    print("Copy server.crt (never server.key) to each agent computer and pass it with --ca.")


if __name__ == "__main__":
    main()
