"""Vérificateurs v1.2.1 : citation déterministe dans un seul segment (J2) & juge NLI inter-familles (J3)."""

import re
import unicodedata
from dataclasses import dataclass

from brain.domain.models import SourceSegment
from brain.domain.ontology import DomainSensitivity, EpistemicMode, NliVerdict
from brain.pipelines.llm_gateway import NLI_JUDGE_SYSTEM_PROMPT, NLIGateway
from brain.storage.database import DatabaseManager

__all__ = [
    "NLI_JUDGE_SYSTEM_PROMPT",
    "NLIVerificationResult",
    "QuoteVerificationResult",
    "verify_entailment_nli",
    "verify_quote_in_segment",
]

_WS_RUN_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class QuoteVerificationResult:
    """Résultat de la vérification déterministe d'une citation dans un seul segment L0."""

    verified: bool
    char_start: int | None
    char_end: int | None
    matched_quote: str | None
    reason: str | None = None


def _collapse_with_mapping(text: str) -> tuple[str, list[int]]:
    """Normalise NFC et replie les espaces multiples en conservant l'index d'origine par caractère."""
    nfc = unicodedata.normalize("NFC", text)
    out_chars: list[str] = []
    index_map: list[int] = []
    in_ws = False

    for idx, ch in enumerate(nfc):
        if ch.isspace():
            if not in_ws and out_chars:
                out_chars.append(" ")
                index_map.append(idx)
            in_ws = True
        else:
            in_ws = False
            out_chars.append(ch)
            index_map.append(idx)

    if out_chars and out_chars[-1] == " ":
        out_chars.pop()
        index_map.pop()

    return "".join(out_chars), index_map


def verify_quote_in_segment(
    full_l0_text: str,
    segment: SourceSegment,
    quote: str,
) -> QuoteVerificationResult:
    """Vérifie qu'une citation existe mot pour mot dans un seul `SourceSegment` (hors frontmatter)."""
    if not quote or not quote.strip():
        return QuoteVerificationResult(
            verified=False,
            char_start=None,
            char_end=None,
            matched_quote=None,
            reason="Citation vide.",
        )

    seg_slice = full_l0_text[segment.char_start : segment.char_end]
    norm_quote = unicodedata.normalize("NFC", quote)

    # 1. Correspondance exacte mot-pour-mot dans le segment
    exact_idx = seg_slice.find(norm_quote)
    if exact_idx != -1:
        start = segment.char_start + exact_idx
        end = start + len(norm_quote)
        return QuoteVerificationResult(
            verified=True,
            char_start=start,
            char_end=end,
            matched_quote=full_l0_text[start:end],
        )

    # 2. Tolérance stricte aux retours à la ligne / espaces multiples (même mots exacts)
    collapsed_seg, idx_map = _collapse_with_mapping(seg_slice)
    collapsed_quote = _WS_RUN_RE.sub(" ", norm_quote).strip()
    if not collapsed_quote:
        return QuoteVerificationResult(
            verified=False,
            char_start=None,
            char_end=None,
            matched_quote=None,
            reason="Citation vide après normalisation.",
        )

    c_idx = collapsed_seg.find(collapsed_quote)
    if c_idx != -1:
        rel_start = idx_map[c_idx]
        last_c_idx = c_idx + len(collapsed_quote) - 1
        rel_end = idx_map[last_c_idx] + 1
        start = segment.char_start + rel_start
        end = segment.char_start + rel_end
        return QuoteVerificationResult(
            verified=True,
            char_start=start,
            char_end=end,
            matched_quote=full_l0_text[start:end],
        )

    return QuoteVerificationResult(
        verified=False,
        char_start=None,
        char_end=None,
        matched_quote=None,
        reason="Citation introuvable mot-pour-mot dans ce segment L0.",
    )


@dataclass(frozen=True)
class NLIVerificationResult:
    """Résultat de la vérification NLI inter-familles entre une citation L0 et un claim (§6.C)."""

    verdict: NliVerdict
    model_id: str
    passed: bool
    rationale: str = ""
    rejected_reason: str | None = None


def verify_entailment_nli(
    nli_gateway: NLIGateway,
    *,
    db: DatabaseManager,
    source_id: str,
    quote: str,
    claim_text: str,
    epistemic_mode: EpistemicMode = EpistemicMode.ASSERTED,
    attribution: str | None = None,
    qualifier: str | None = None,
    sensitivity_level: DomainSensitivity = DomainSensitivity.NORMAL,
    extractor_model_id: str | None = None,
) -> NLIVerificationResult:
    """Étape 6 (`verify_entailment_nli`) : vérifie par un juge NLI d'une autre famille que la citation soutient le claim."""
    call_res = nli_gateway.judge_nli(
        db=db,
        source_id=source_id,
        quote=quote,
        claim_text=claim_text,
        epistemic_mode=epistemic_mode,
        attribution=attribution,
        qualifier=qualifier,
        sensitivity_level=sensitivity_level,
        extractor_model_id=extractor_model_id,
    )
    passed = call_res.verdict == NliVerdict.ENTAILS
    rejected_reason = None if passed else f"nli_{call_res.verdict.value}"
    return NLIVerificationResult(
        verdict=call_res.verdict,
        model_id=call_res.model_id,
        passed=passed,
        rationale=call_res.rationale,
        rejected_reason=rejected_reason,
    )
