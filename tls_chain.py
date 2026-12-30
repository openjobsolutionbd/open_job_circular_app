"""Some .gov.bd servers do not send their intermediate certificate. Browsers fetch it
themselves, requests does not. This fetches it and still verifies up to a trusted root."""
import os
import ssl
import tempfile
from urllib.parse import urlparse

import certifi
import requests
from requests.adapters import HTTPAdapter

TRUSTED_ROOTS = certifi.where()


def _decode(pem):
    with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as f:
        f.write(pem)
    try:
        return ssl._ssl._test_decode_cert(f.name)
    finally:
        os.unlink(f.name)


def _first_cert(data):
    if not data.startswith(b"-----BEGIN"):
        return ssl.DER_cert_to_PEM_cert(data)
    end = "-----END CERTIFICATE-----"
    return data.decode("ascii").split(end)[0] + end + "\n"


class _Adapter(HTTPAdapter):
    def __init__(self, context):
        self.context = context
        super().__init__()

    def init_poolmanager(self, *args, **kwargs):
        kwargs["ssl_context"] = self.context
        return super().init_poolmanager(*args, **kwargs)


def get_with_missing_issuers(url, **kwargs):
    target = urlparse(url)
    pem = ssl.get_server_certificate((target.hostname, target.port or 443), timeout=30)
    extra = []
    for _ in range(3):
        issuers = _decode(pem).get("caIssuers", ())
        if not issuers:
            break
        try:
            response = requests.get(issuers[0], timeout=30)
            response.raise_for_status()
            pem = _first_cert(response.content)
            info = _decode(pem)
        except (OSError, ValueError):
            break  # e.g. a .p7c file higher up; what we already have is usually enough
        if info["issuer"] == info["subject"]:
            break  # a downloaded root is never trusted
        extra.append(pem)

    context = ssl.create_default_context(cafile=TRUSTED_ROOTS)
    if extra:
        context.load_verify_locations(cadata="".join(extra))
    # a downloaded certificate only completes the path, it is never the trust anchor
    context.verify_flags &= ~getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
    session = requests.Session()
    session.mount("https://", _Adapter(context))
    return session.get(url, verify=TRUSTED_ROOTS, **kwargs)
