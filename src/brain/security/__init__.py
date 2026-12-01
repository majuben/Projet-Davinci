"""Module de sécurité : authentification par clé API, scanner de secrets, garde-fou SSRF."""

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
from brain.security.ssrf_guard import (
    DEFAULT_FETCH_MAX_BYTES,
    FetchedWebPayload,
    SSRFBlockedError,
    ValidatedTarget,
    check_blocked_ip,
    default_dns_resolver,
    safe_fetch_bytes,
    validate_and_pin_url,
)

__all__ = [
    "DEFAULT_FETCH_MAX_BYTES",
    "AuthenticationError",
    "FetchedWebPayload",
    "SSRFBlockedError",
    "SecretDetectedError",
    "SecretFinding",
    "SecretScanResult",
    "ValidatedTarget",
    "authenticate_api_key",
    "check_blocked_ip",
    "default_dns_resolver",
    "hash_api_key",
    "issue_client_key",
    "revoke_client_key",
    "safe_fetch_bytes",
    "scan_and_handle_secrets",
    "scan_secrets",
    "validate_and_pin_url",
]
