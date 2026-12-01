"""Scanner de secrets avant écriture L0 (§6.A, §8 : rejet CLI/import ou rédaction hook)."""

import re
from dataclasses import dataclass

REDACTED_PLACEHOLDER = "[REDACTED_SECRET]"

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "private_key",
        re.compile(
            r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----[\s\S]*?-----END (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"
        ),
    ),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}\b")),
    ("openai_or_sk_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    (
        "bearer_token",
        re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{24,}\b"),
    ),
    (
        "generic_secret_assignment",
        re.compile(
            r"(?im)^([ \t]*(?:api[_-]?key|secret[_-]?key|password|passwd|auth[_-]?token|access[_-]?token)\s*[:=]\s*['\"]?)([^\s'\"]{8,})(['\"]?)"
        ),
    ),
)


@dataclass(frozen=True)
class SecretFinding:
    """Métadonnée non sensible d'un secret détecté (jamais la valeur en clair)."""

    rule_name: str
    char_start: int
    char_end: int


@dataclass(frozen=True)
class SecretScanResult:
    cleaned_text: str
    redacted: bool
    findings: list[SecretFinding]


class SecretDetectedError(ValueError):
    """Levée lorsque du contenu CLI/import/MCP contient un secret (rejet avant L0)."""

    def __init__(self, findings: list[SecretFinding]) -> None:
        rules = ", ".join(sorted({f.rule_name for f in findings}))
        super().__init__(
            f"Secret détecté avant écriture L0 ({rules}). Capture rejetée pour protéger le Vault/Git."
        )
        self.findings = findings


def scan_secrets(text: str) -> list[SecretFinding]:
    """Détecte les motifs de secrets sans exposer les valeurs."""
    findings: list[SecretFinding] = []
    for rule_name, pattern in _SECRET_PATTERNS:
        for match in pattern.finditer(text):
            if rule_name == "generic_secret_assignment":
                findings.append(
                    SecretFinding(
                        rule_name=rule_name,
                        char_start=match.start(2),
                        char_end=match.end(2),
                    )
                )
            else:
                findings.append(
                    SecretFinding(
                        rule_name=rule_name,
                        char_start=match.start(),
                        char_end=match.end(),
                    )
                )
    findings.sort(key=lambda f: (f.char_start, f.char_end))
    return findings


def scan_and_handle_secrets(text: str, *, redact: bool) -> SecretScanResult:
    """Applique la politique §6.A : rejet (`redact=False`) ou rédaction `[REDACTED_SECRET]` (`redact=True`)."""
    findings = scan_secrets(text)
    if not findings:
        return SecretScanResult(cleaned_text=text, redacted=False, findings=[])

    if not redact:
        raise SecretDetectedError(findings)

    # Rédaction en partant de la fin pour préserver les indices précédents (sans chevauchement)
    merged: list[SecretFinding] = []
    for f in findings:
        if merged and f.char_start < merged[-1].char_end:
            prev = merged[-1]
            merged[-1] = SecretFinding(
                rule_name=prev.rule_name,
                char_start=prev.char_start,
                char_end=max(prev.char_end, f.char_end),
            )
        else:
            merged.append(f)

    chars = list(text)
    for f in reversed(merged):
        chars[f.char_start : f.char_end] = list(REDACTED_PLACEHOLDER)

    return SecretScanResult(
        cleaned_text="".join(chars),
        redacted=True,
        findings=merged,
    )
