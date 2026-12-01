"""Tests Étape 3.1 : Juge NLI inter-familles (Sleep étape 6) & `fetch_source` durci anti-SSRF."""

import gzip
from pathlib import Path

import httpx
import pytest

from brain.config import BrainSettings
from brain.core import BrainService
from brain.domain import (
    Actor,
    ActorKind,
    AuthorVoice,
    CaptureChannel,
    Claim,
    ClaimEvidence,
    ClaimType,
    DomainSensitivity,
    EpistemicClass,
    EpistemicMode,
    EventType,
    NliVerdict,
    ReviewState,
    SourceType,
    TrustTier,
)
from brain.pipelines import (
    EXTRACTION_PROMPT_VERSION,
    NLI_PROMPT_VERSION,
    ExtractedClaimCandidate,
    ExtractionCallResult,
    NLICallResult,
    fetch_source,
    get_model_family,
    log_llm_usage,
    run_sleep,
    select_model_for_source,
    select_nli_model_for_source,
)
from brain.retrieval import DeterministicHashEmbedder
from brain.security import (
    SecretDetectedError,
    SSRFBlockedError,
    check_blocked_ip,
    validate_and_pin_url,
)
from brain.storage import (
    ClaimEvidenceRow,
    ClaimRow,
    LLMUsageRow,
    MemoryEventRow,
    SourcePipelineRow,
)


class FakeExtractAndNLIGateway:
    """Stub injectable implémentant à la fois `LLMGateway` et `NLIGateway` (§6.C étape 6)."""

    def __init__(self, settings: BrainSettings, extract_fn, nli_fn) -> None:
        self.settings = settings
        self._extract_fn = extract_fn
        self._nli_fn = nli_fn
        self._spent_usd = 0.0
        self.extract_calls: list[dict] = []
        self.nli_calls: list[dict] = []

    @property
    def spent_usd(self) -> float:
        return self._spent_usd

    def extract_claims(
        self,
        *,
        db,
        source_id: str,
        segment_text: str,
        sensitivity_level: DomainSensitivity,
        max_claims: int,
        retry_feedback: str | None = None,
    ) -> ExtractionCallResult:
        model_id, route = select_model_for_source(self.settings, sensitivity_level)
        self.extract_calls.append(
            {"source_id": source_id, "model_id": model_id, "route": route}
        )
        candidates = self._extract_fn(segment_text, retry_feedback)[:max_claims]
        cost = 0.001
        self._spent_usd += cost
        log_llm_usage(
            db,
            pipeline_name="sleep_extract",
            source_id=source_id,
            model_id=model_id,
            sensitivity_route=route,
            tokens_in=80,
            tokens_cached=0,
            tokens_out=30,
            cost_usd=cost,
        )
        return ExtractionCallResult(
            candidates=candidates,
            model_id=model_id,
            prompt_version=EXTRACTION_PROMPT_VERSION,
            sensitivity_route=route,
            tokens_in=80,
            tokens_out=30,
            tokens_cached=0,
            cost_usd=cost,
        )

    def judge_nli(
        self,
        *,
        db,
        source_id: str,
        quote: str,
        claim_text: str,
        epistemic_mode: EpistemicMode,
        attribution: str | None,
        qualifier: str | None,
        sensitivity_level: DomainSensitivity,
        extractor_model_id: str | None = None,
    ) -> NLICallResult:
        model_id, route = select_nli_model_for_source(
            self.settings,
            sensitivity_level,
            extractor_model_id=extractor_model_id,
        )
        verdict, rationale = self._nli_fn(quote, claim_text, epistemic_mode, attribution)
        self.nli_calls.append(
            {
                "source_id": source_id,
                "model_id": model_id,
                "route": route,
                "verdict": verdict,
                "extractor_model_id": extractor_model_id,
            }
        )
        cost = 0.0005
        self._spent_usd += cost
        log_llm_usage(
            db,
            pipeline_name="sleep_nli",
            source_id=source_id,
            model_id=model_id,
            sensitivity_route=route,
            tokens_in=60,
            tokens_cached=0,
            tokens_out=15,
            cost_usd=cost,
        )
        return NLICallResult(
            verdict=verdict,
            model_id=model_id,
            prompt_version=NLI_PROMPT_VERSION,
            sensitivity_route=route,
            tokens_in=60,
            tokens_out=15,
            tokens_cached=0,
            cost_usd=cost,
            rationale=rationale,
        )


def test_cross_family_nli_model_selection_and_sensitive_guardrails():
    assert get_model_family("deepseek/deepseek-chat") == "deepseek"
    assert get_model_family("gemini/gemini-2.5-flash") == "gemini"
    assert get_model_family("ollama/qwen2.5:7b") == "qwen"
    assert get_model_family("ollama/llama3.1:8b") == "llama"

    settings = BrainSettings(_env_file=None)
    nli_norm, r_norm = select_nli_model_for_source(settings, DomainSensitivity.NORMAL)
    assert nli_norm == "gemini/gemini-2.5-flash"
    assert r_norm == DomainSensitivity.NORMAL

    nli_sens, r_sens = select_nli_model_for_source(settings, DomainSensitivity.SENSITIVE)
    assert nli_sens == "ollama/llama3.1:8b"
    assert r_sens == DomainSensitivity.SENSITIVE

    # Même famille interdite
    bad_same_family = BrainSettings(
        _env_file=None,
        llm_extract_model="gemini/gemini-2.5-pro",
        llm_nli_model="gemini/gemini-2.5-flash",
    )
    with pytest.raises(ValueError, match="famille de modèles distincte"):
        select_nli_model_for_source(bad_same_family, DomainSensitivity.NORMAL)

    # Cloud interdit sur source sensible
    bad_cloud_sens = BrainSettings(_env_file=None, llm_sensitive_nli_model="gemini/gemini-2.5-flash")
    with pytest.raises(ValueError, match="strictement local"):
        select_nli_model_for_source(bad_cloud_sens, DomainSensitivity.SENSITIVE)


def test_sleep_step6_nli_entails_darija_rejects_modality_drift_and_backfills_pending(tmp_path: Path):
    settings = BrainSettings(
        _env_file=None,
        data_dir=tmp_path / "data",
        vault_dir=tmp_path / "vault",
        vault_sensitive_dir=tmp_path / "vault-sensitive",
        db_path=tmp_path / "data" / "brain.db",
        vault_git_auto_commit=False,
    )
    svc = BrainService(settings)
    svc.register_actor(
        Actor(
            actor_id="user:cli",
            actor_kind=ActorKind.HUMAN_CHANNEL,
            may_write_user_voice=True,
            may_resolve=True,
        )
    )
    svc.register_actor(Actor(actor_id="sleep_worker", actor_kind=ActorKind.SYSTEM), by_actor_id="user:cli")
    svc.register_actor(Actor(actor_id="mcp:agent", actor_kind=ActorKind.MCP_CLIENT), by_actor_id="user:cli")

    # 1. Note utilisateur (Darija/Arabizi + glissement de modalité + contradiction)
    svc.capture_and_freeze(
        "Khassna nkhdmo b SQLite WAL hit sri3 w fiable.\n"
        "Ymkne njrrbo Postgres men be3d ila kber l-trafic.",
        source_type=SourceType.USER_NOTE,
        capture_channel=CaptureChannel.CLI,
        actor_id="user:cli",
    )

    # 2. Claim pré-existant proposé par MCP sans verdict NLI (`nli_verdict=None`)
    src_ext, segs_ext, _ = svc.capture_and_freeze(
        "Le chiffrement disque protège les sauvegardes locales.",
        source_type=SourceType.AGENT_REPORT,
        capture_channel=CaptureChannel.MCP,
        actor_id="mcp:agent",
    )
    pending_claim = Claim(
        claim_text="Le chiffrement disque protège les sauvegardes locales.",
        claim_type=ClaimType.FACT,
        voice=AuthorVoice.AUGMENTED,
        proposed_by="mcp:agent",
        author_ref="mcp:agent",
        review_state=ReviewState.UNREVIEWED,
        epistemic_class=EpistemicClass.EXPLORATORY,
    )
    pending_ev = ClaimEvidence(
        claim_id=pending_claim.claim_id,
        source_id=src_ext.source_id,
        segment_id=segs_ext[0].segment_id,
        quote="Le chiffrement disque protège les sauvegardes locales.",
        char_start=segs_ext[0].char_start,
        char_end=segs_ext[0].char_end,
        is_primary=True,
        source_origin=src_ext.source_origin,
        nli_verdict=None,
    )
    svc.store.propose_claim(pending_claim, pending_ev, actor_id="mcp:agent")

    # 3. Box sensible -> juge NLI local uniquement
    sens_box = svc.create_box(
        slug="sante-priv", display_name="Santé", actor_id="user:cli", is_sensitive=True
    )
    svc.capture_and_freeze(
        "Prendre de la vitamine D le matin en hiver.",
        source_type=SourceType.USER_NOTE,
        capture_channel=CaptureChannel.CLI,
        actor_id="user:cli",
        box_id=sens_box.box_id,
    )

    def _extract(seg_text: str, _fb: str | None):
        if "SQLite WAL" in seg_text:
            return [
                ExtractedClaimCandidate(
                    claim_text="Il faut utiliser SQLite WAL car il est rapide et fiable.",
                    claim_type=ClaimType.DECISION,
                    epistemic_mode=EpistemicMode.ASSERTED,
                    evidence_quote="Khassna nkhdmo b SQLite WAL hit sri3 w fiable.",
                ),
                # Glissement de modalité : "Ymkne" (peut-être / hypothétique) transformé en fait affirmé
                ExtractedClaimCandidate(
                    claim_text="Nous migrerons obligatoirement vers Postgres.",
                    claim_type=ClaimType.DECISION,
                    epistemic_mode=EpistemicMode.ASSERTED,
                    evidence_quote="Ymkne njrrbo Postgres men be3d ila kber l-trafic.",
                ),
            ]
        if "vitamine D" in seg_text:
            return [
                ExtractedClaimCandidate(
                    claim_text="Prendre la vitamine D le matin en hiver.",
                    claim_type=ClaimType.PROCEDURE,
                    evidence_quote="Prendre de la vitamine D le matin en hiver.",
                )
            ]
        return []

    def _nli(quote: str, claim_text: str, mode: EpistemicMode, _attr: str | None):
        if "Khassna nkhdmo b SQLite WAL" in quote and "SQLite WAL" in claim_text:
            return NliVerdict.ENTAILS, "Citation Darija/Arabizi soutient fidèlement le claim FR."
        if "Ymkne" in quote and mode == EpistemicMode.ASSERTED and "obligatoirement" in claim_text:
            return NliVerdict.NEUTRAL, "Hypothèse transformée à tort en obligation."
        return NliVerdict.ENTAILS, "Citation directe."

    gateway = FakeExtractAndNLIGateway(settings, _extract, _nli)
    embedder = DeterministicHashEmbedder(dim=64)
    report = run_sleep(svc, gateway=gateway, embedder=embedder)

    # 1 claim Darija accepté + 1 rejeté par NLI (modalité) + 1 backfill EVIDENCE_VERIFIED + 1 claim sensible accepté
    assert report.proposed_claims == 2
    assert report.nli_rejected_claims == 1
    assert report.nli_verified_claims == 3
    assert any(r["reason"] == "nli_neutral" for r in report.rejected_garbage)

    # Vérifie en base principale : 1 claim SQLite WAL (`entails`) + claim MCP rétro-vérifié (`EVIDENCE_VERIFIED`)
    with svc.db.session() as session:
        all_claims = list(session.query(ClaimRow).all())
        assert {c.claim_text for c in all_claims} == {
            "Il faut utiliser SQLite WAL car il est rapide et fiable.",
            "Le chiffrement disque protège les sauvegardes locales.",
        }
        ev_rows = list(session.query(ClaimEvidenceRow).all())
        assert all(ev.nli_verdict == NliVerdict.ENTAILS.value for ev in ev_rows)
        assert all(ev.nli_model_id == settings.llm_nli_model for ev in ev_rows)

        ev_types = [r.event_type for r in session.query(MemoryEventRow).all()]
        assert EventType.EVIDENCE_VERIFIED.value in ev_types

        nli_usage = list(
            session.query(LLMUsageRow).filter(LLMUsageRow.pipeline_name == "sleep_nli").all()
        )
        assert len(nli_usage) == 3  # 2 nouveaux (dont 1 rejeté) + 1 backfill
        assert session.get(SourcePipelineRow, (src_ext.source_id, "nli_verified")).status == "done"

    # Vérifie que la box sensible a utilisé le juge NLI local (`ollama/llama3.1:8b`), jamais `gemini`
    sens_silo = svc._open_sensitive_silo("sante-priv")
    with sens_silo.db.session() as session:
        sens_ev = session.query(ClaimEvidenceRow).one()
        assert sens_ev.nli_verdict == NliVerdict.ENTAILS.value
        assert sens_ev.nli_model_id == settings.llm_sensitive_nli_model

    # Idempotence au second passage Sleep
    nli_calls_before = len(gateway.nli_calls)
    report2 = run_sleep(svc, gateway=gateway, embedder=embedder)
    assert len(gateway.nli_calls) == nli_calls_before
    assert report2.nli_verified_claims == 0
    svc.close()


def test_ssrf_guard_blocks_private_cgnat_ipv6_mapped_ports_and_redirects():
    blocked_ips = [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.5.4",
        "192.168.1.10",
        "169.254.169.254",  # Metadata / link-local
        "100.64.0.5",  # CGNAT (§6.B)
        "0.0.0.0",
        "224.0.0.1",
        "::1",
        "fc00::1",
        "fd12:3456:789a::1",
        "fe80::1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "::ffff:100.64.0.1",
    ]
    for ip in blocked_ips:
        assert check_blocked_ip(ip) is not None, f"{ip} aurait dû être bloqué"

    assert check_blocked_ip("93.184.216.34") is None

    for bad_url in [
        "file:///etc/passwd",
        "ftp://example.com/data.txt",
        "https://user:pass@example.com/",
        "https://localhost/admin",
        "http://metadata.google.internal/computeMetadata/v1/",
        "https://public.example.org:8443/api",
        "http://100.64.10.2/internal",
        "http://[::ffff:127.0.0.1]/",
    ]:
        with pytest.raises(SSRFBlockedError):
            validate_and_pin_url(bad_url, dns_resolver=lambda _h, _p: ["93.184.216.34"])

    # Si le DNS retourne une IP publique + une IP privée, blocage total
    with pytest.raises(SSRFBlockedError):
        validate_and_pin_url(
            "https://dual.example.org/doc",
            dns_resolver=lambda _h, _p: ["93.184.216.34", "10.0.0.8"],
        )

    # Liste blanche de domaines
    with pytest.raises(SSRFBlockedError):
        validate_and_pin_url(
            "https://untrusted.example.com/a",
            allowed_domains=["docs.python.org"],
            dns_resolver=lambda _h, _p: ["151.101.1.223"],
        )

    pinned = validate_and_pin_url(
        "https://docs.python.org/3/library/sqlite3.html?highlight=wal",
        allowed_domains=["python.org"],
        dns_resolver=lambda _h, _p: ["151.101.1.223"],
    )
    assert pinned.pinned_url == "https://151.101.1.223:443/3/library/sqlite3.html?highlight=wal"
    assert pinned.host_header == "docs.python.org"


def test_fetch_source_ip_pinning_redirect_ssrf_size_limit_secrets_and_mcp_trust(tmp_path: Path):
    settings = BrainSettings(
        _env_file=None,
        data_dir=tmp_path / "data",
        vault_dir=tmp_path / "vault",
        vault_sensitive_dir=tmp_path / "vault-sensitive",
        db_path=tmp_path / "data" / "brain.db",
        vault_git_auto_commit=False,
        fetch_max_bytes=4096,
    )
    svc = BrainService(settings)
    svc.register_actor(Actor(actor_id="mcp:researcher", actor_kind=ActorKind.MCP_CLIENT))

    recorded_requests: list[httpx.Request] = []
    dns_map = {
        "docs.example.org": ["93.184.216.34"],
        "redir.example.org": ["93.184.216.35"],
        "bomb.example.org": ["93.184.216.36"],
        "secret.example.org": ["93.184.216.37"],
    }

    def _dns(host: str, _port: int) -> list[str]:
        return dns_map[host]

    def _handler(request: httpx.Request) -> httpx.Response:
        recorded_requests.append(request)
        host_hdr = request.headers.get("host", "")
        if host_hdr == "docs.example.org":
            html = (
                "<!doctype html><html><head><title>SQLite Docs</title>"
                "<script>evil()</script></head>"
                "<body><h1>WAL Mode</h1><p>Use PRAGMA journal_mode=WAL.</p></body></html>"
            )
            return httpx.Response(200, text=html, headers={"content-type": "text/html; charset=utf-8"})
        if host_hdr == "redir.example.org":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})
        if host_hdr == "bomb.example.org":
            compressed = gzip.compress(b"A" * 10000)
            return httpx.Response(
                200,
                content=compressed,
                headers={"content-type": "text/plain", "content-encoding": "gzip"},
            )
        if host_hdr == "secret.example.org":
            return httpx.Response(
                200,
                text="Clé exposée : sk-live-secret1234567890abcdefghijklmnop",
                headers={"content-type": "text/plain"},
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)

    # 1. Succès via agent MCP : IP épinglée + Host + SNI + trust_tier='unverified_web' + voice='augmented'
    res = fetch_source(
        svc,
        "https://docs.example.org/wal",
        actor_id="mcp:researcher",
        dns_resolver=_dns,
        transport=transport,
    )
    assert recorded_requests[0].url.host == "93.184.216.34"
    assert recorded_requests[0].headers["host"] == "docs.example.org"
    assert recorded_requests[0].extensions.get("sni_hostname") == "docs.example.org"
    assert res.resolved_ip == "93.184.216.34"
    assert res.source.capture_channel == CaptureChannel.FETCH_SOURCE
    assert res.source.trust_tier == TrustTier.UNVERIFIED_WEB
    assert all(seg.voice == AuthorVoice.AUGMENTED for seg in res.segments)
    l0_text = svc.vault.read_l0_text(res.source.file_path)
    assert "WAL Mode" in l0_text and "evil()" not in l0_text

    # 2. Redirection vers IP metadata bloquée AVANT connexion à 169.254.169.254
    with pytest.raises(SSRFBlockedError, match="169.254"):
        fetch_source(
            svc,
            "https://redir.example.org/start",
            actor_id="mcp:researcher",
            dns_resolver=_dns,
            transport=transport,
        )

    # 3. Limite post-décompression (anti-bombe gzip)
    with pytest.raises(SSRFBlockedError, match="décompressé"):
        fetch_source(
            svc,
            "https://bomb.example.org/big.gz",
            actor_id="mcp:researcher",
            dns_resolver=_dns,
            transport=transport,
        )

    # 4. Scanner de secrets avant écriture L0
    with pytest.raises(SecretDetectedError):
        fetch_source(
            svc,
            "https://secret.example.org/leak",
            actor_id="mcp:researcher",
            dns_resolver=_dns,
            transport=transport,
        )

    svc.close()
