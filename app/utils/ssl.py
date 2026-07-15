from __future__ import annotations

import os
from pathlib import Path


def configure_ssl_certificates() -> str | None:
    """Configure HTTPS clients for Windows/local development."""
    try:
        import truststore

        truststore.inject_into_ssl()
        os.environ["TRAVEL_AI_SSL_PROVIDER"] = "truststore"
    except ImportError:
        os.environ["TRAVEL_AI_SSL_PROVIDER"] = "certifi"
    except Exception:
        os.environ["TRAVEL_AI_SSL_PROVIDER"] = "certifi"

    try:
        import certifi
    except ImportError:
        return None

    ca_bundle = Path(certifi.where())
    if not ca_bundle.exists():
        return None

    ca_path = str(ca_bundle)
    for name in (
        "SSL_CERT_FILE",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "GRPC_DEFAULT_SSL_ROOTS_FILE_PATH",
        "HTTPLIB2_CA_CERTS",
    ):
        current = os.environ.get(name)
        if not current or not Path(current).exists():
            os.environ[name] = ca_path
    return ca_path
