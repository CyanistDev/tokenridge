"""TLS trust settings for calls to benchmarked endpoints.

Ways to reach an HTTPS endpoint with a private or self-signed certificate:
  1. App-wide: an admin adds the CA certificate on the Settings page (stored in the database).
  2. App-wide: put *.pem / *.crt files in the CA_CERTS_DIR folder (mounted from ./certs).
  3. Per endpoint: switch certificate verification off (insecure, for labs).
"""

import os
import ssl
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes

CA_CERTS_DIR = Path(os.getenv("CA_CERTS_DIR", "/certs"))


def describe_pem(pem: str) -> dict:
    """Read a PEM certificate. Raises ValueError when it is not valid."""
    try:
        certs = x509.load_pem_x509_certificates(pem.encode())
        ssl.create_default_context().load_verify_locations(cadata=pem)
    except Exception as exc:
        raise ValueError(f"not a valid PEM certificate ({exc})") from exc
    first = certs[0]
    return {
        "subject": first.subject.rfc4514_string(),
        "expires": first.not_valid_after_utc.date().isoformat(),
        "fingerprint": first.fingerprint(hashes.SHA256()).hex(":")[:47],
        "count": len(certs),
    }


def verify_setting(tls_verify: bool, trusted_pems: list[str]):
    """Value for httpx's `verify=`: False, or an SSL context with the extra CAs."""
    if not tls_verify:
        return False
    context = ssl.create_default_context()  # the normal public CAs
    if CA_CERTS_DIR.is_dir():
        for file in sorted(CA_CERTS_DIR.iterdir()):
            if file.suffix.lower() in (".pem", ".crt", ".cer"):
                context.load_verify_locations(cafile=str(file))
    for pem in trusted_pems:
        context.load_verify_locations(cadata=pem)
    return context
