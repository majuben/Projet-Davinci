"""Module de sécurité : authentification par clé API, scanner de secrets."""

from brain.security.auth import (
    AuthenticationError,
    authenticate_api_key,
    hash_api_key,
    issue_client_key,
    revoke_client_key,
)
from brain.security.secrets_scanner import (
    SecretDetectedError,
    SecretFinding,
    SecretScanResult,
    scan_and_handle_secrets,
    scan_secrets,
)

__all__ = [
    "AuthenticationError",
    "SecretDetectedError",
    "SecretFinding",
    "SecretScanResult",
    "authenticate_api_key",
    "hash_api_key",
    "issue_client_key",
    "revoke_client_key",
    "scan_and_handle_secrets",
    "scan_secrets",
]
