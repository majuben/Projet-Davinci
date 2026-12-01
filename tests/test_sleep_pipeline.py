"""Tests Étape 2.3 : FastEmbedder Qwen3 lazy-load, Darija/Arabizi, Verifiers, LLMGateway & Sleep."""

from pathlib import Path

from brain.config import BrainSettings
from brain.core import BrainService
from brain.domain import (
    Actor,
    ActorKind,
    AuthorVoice,
    CaptureChannel,
    ClaimType,
    DomainSensitivity,
    ReviewState,
    SourceType,
)
from brain.pipelines import (
    EXTRACTION_PROMPT_VERSION,
    NLI_JUDGE_SYSTEM_PROMPT,
    ExtractedClaimCandidate,
    ExtractionCallResult,
    import_local,
    log_llm_usage,
    run_sleep,
    select_model_for_source,
    verify_quote_in_segment,
)
from brain.retrieval import DeterministicHashEmbedder, FastEmbedder, search_memory
from brain.storage import ClaimEvidenceRow, ClaimRow, LLMUsageRow, SourcePipelineRow


class FakeLLMGateway:
    """Stub injectable pour tester `run_sleep` sans clé API tout en traçant `llm_usage`."""

    def __init__(self, settings: BrainSettings, handler) -> None:
        self.settings = settings
        self._handler = handler
        self._spent_usd = 0.0
        self.calls: list[dict] = []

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
        self.calls.append(
            {
                "source_id": source_id,
                "segment_text": segment_text,
                "sensitivity_level": sensitivity_level,
                "model_id": model_id,
                "route": route,
                "retry_feedback": retry_feedback,
            }
        )
        candidates = self._handler(segment_text, retry_feedback)[:max_claims]
        cost = 0.001
        self._spent_usd += cost
        log_llm_usage(
            db,
            pipeline_name="sleep_extract",
            source_id=source_id,
            model_id=model_id,
            sensitivity_route=route,
            tokens_in=100,
            tokens_cached=0,
            tokens_out=40,
            cost_usd=cost,
        )
        return ExtractionCallResult(
            candidates=candidates,
            model_id=model_id,
            prompt_version=EXTRACTION_PROMPT_VERSION,
            sensitivity_route=route,
            tokens_in=100,
            tokens_out=40,
            tokens_cached=0,
            cost_usd=cost,
        )


def test_qwen3_default_lazy_loading_and_unicode_darija_hash_embedder():
    settings = BrainSettings(_env_file=None)
    assert settings.embedding_model == "Qwen/Qwen3-Embedding-0.6B-Q"
    assert settings.embedding_dim == 1024

    # Lazy-loading : aucun modèle ONNX chargé à l'instanciation
    fe = FastEmbedder(model_name=settings.embedding_model, dim=settings.embedding_dim)
    assert fe.is_loaded is False
    assert hasattr(fe, "embed_query")
    assert hasattr(fe, "embed_passages")

    # DeterministicHashEmbedder gère aussi l'écriture arabe (Darija) et l'Arabizi
    he = DeterministicHashEmbedder(dim=64)
    v_ar = he.embed_query("الدارجة المغربية مزيانة")
    v_arabizi = he.embed_passages(["3lach khassna nkhdmo b SQLite WAL mzyan"])[0]
    assert len(v_ar) == 64 and any(x != 0.0 for x in v_ar)
    assert len(v_arabizi) == 64 and any(x != 0.0 for x in v_arabizi)


def test_darija_arabizi_quote_verification_and_nli_prompt(tmp_path: Path):
    # Garde-fou (a) : le prompt NLI mentionne explicitement Darija/Arabizi -> entails
    lower_nli = NLI_JUDGE_SYSTEM_PROMPT.lower()
    assert "darija" in lower_nli and "arabizi" in lower_nli and "entails" in lower_nli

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
    svc.register_actor(
        Actor(actor_id="sleep_worker", actor_kind=ActorKind.SYSTEM),
        by_actor_id="user:cli",
    )

    darija_note = (
        "Khassna nbqaw 3la SQLite WAL f had l-projet, hit sri3 w bla serveur.\n"
        "الدارجة : خاصنا نحتافظو بالملفات الأصلية ديما.\n"
        "> Citation externe en anglais: keep raw evidence immutable."
    )
    _src, segs, frozen = svc.capture_and_freeze(
        darija_note,
        source_type=SourceType.USER_NOTE,
        capture_channel=CaptureChannel.CLI,
        actor_id="user:cli",
    )

    # Le segment 0 est `own` (`user`), le segment 1 est `quoted` (`augmented`)
    own_seg = segs[0]
    assert own_seg.voice == AuthorVoice.USER

    # Garde-fou (b) : vérifie une citation exacte Darija + Arabizi dans le segment
    quote_arabizi = "Khassna nbqaw 3la SQLite WAL f had l-projet"
    qres1 = verify_quote_in_segment(frozen.full_text, own_seg, quote_arabizi)
    assert qres1.verified is True
    assert frozen.full_text[qres1.char_start : qres1.char_end] == quote_arabizi

    quote_arabic = "خاصنا نحتافظو بالملفات الأصلية ديما"
    qres2 = verify_quote_in_segment(frozen.full_text, own_seg, quote_arabic)
    assert qres2.verified is True
    assert frozen.full_text[qres2.char_start : qres2.char_end] == quote_arabic

    # Sleep propose le claim formulé en FR tout en gardant la citation verbatim en Darija/Arabizi
    def _handler(seg_text: str, _feedback: str | None):
        if "3la SQLite WAL" in seg_text:
            return [
                ExtractedClaimCandidate(
                    claim_text="Il faut conserver SQLite WAL sur ce projet car il est rapide et sans serveur.",
                    claim_type=ClaimType.DECISION,
                    evidence_quote=quote_arabizi,
                ),
                ExtractedClaimCandidate(
                    claim_text="Il faut toujours préserver les fichiers sources originaux.",
                    claim_type=ClaimType.PROCEDURE,
                    evidence_quote=quote_arabic,
                ),
            ]
        return []

    gateway = FakeLLMGateway(settings, _handler)
    embedder = DeterministicHashEmbedder(dim=64)
    report = run_sleep(svc, gateway=gateway, embedder=embedder)

    assert report.proposed_claims == 2
    assert report.rejected_garbage == []

    # Vérifie en base : `claim_text` en FR, `quote` verbatim en Darija/Arabizi, voix dérivée `user`
    with svc.db.session() as session:
        claims = list(session.query(ClaimRow).all())
        evs = list(session.query(ClaimEvidenceRow).all())
        assert all(c.voice == "user" and c.review_state == ReviewState.UNREVIEWED.value for c in claims)
        assert {e.quote for e in evs} == {quote_arabizi, quote_arabic}

    # La recherche en français retrouve bien le claim issu de la note Darija/Arabizi
    hits = search_memory(svc.db, "SQLite WAL rapide sans serveur", embedder, lane="claims")
    assert len(hits) >= 1
    assert "SQLite WAL" in hits[0].claim_text

    svc.close()


def test_sleep_quote_retry_then_garbage_passages_only_and_upstream_routing(tmp_path: Path):
    settings = BrainSettings(
        _env_file=None,
        data_dir=tmp_path / "data",
        vault_dir=tmp_path / "vault",
        vault_sensitive_dir=tmp_path / "vault-sensitive",
        db_path=tmp_path / "data" / "brain.db",
        vault_git_auto_commit=False,
        sleep_max_quote_retries=2,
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
    svc.register_actor(
        Actor(actor_id="sleep_worker", actor_kind=ActorKind.SYSTEM),
        by_actor_id="user:cli",
    )

    # 1. Note normale avec retry réussi sur citation
    src_retry, _, _ = svc.capture_and_freeze(
        "SQLite WAL assure des écritures rapides sans verrou bloquant.",
        source_type=SourceType.USER_NOTE,
        capture_channel=CaptureChannel.CLI,
        actor_id="user:cli",
    )
    # 2. Note avec hallucination persistante -> rejetée en `garbage` après 2 retries
    src_bad, _, _ = svc.capture_and_freeze(
        "Un texte quelconque sans la phrase inventée.",
        source_type=SourceType.USER_NOTE,
        capture_channel=CaptureChannel.CLI,
        actor_id="user:cli",
    )
    # 3. Livre importé (`passages_only`) -> indexé en passages, 0 extraction LLM
    book_path = tmp_path / "manuel.md"
    book_path.write_text("Chapitre 1 : Les preuves brutes survivent aux modèles.", encoding="utf-8")
    imported_book = import_local(svc, book_path, actor_id="user:cli", source_type=SourceType.BOOK_CHAPTER)

    # 4. Box sensible -> routage amont obligatoire vers `llm_sensitive_model` (local)
    sens_box = svc.create_box(
        slug="finance-priv", display_name="Finance", actor_id="user:cli", is_sensitive=True
    )
    src_sens, _, _ = svc.capture_and_freeze(
        "Garder 6 mois de trésorerie de sécurité.",
        source_type=SourceType.USER_NOTE,
        capture_channel=CaptureChannel.CLI,
        actor_id="user:cli",
        box_id=sens_box.box_id,
    )

    def _handler(seg_text: str, retry_feedback: str | None):
        if "verrou bloquant" in seg_text:
            # 1ère tentative : fausse citation ; 2e tentative (avec feedback) : citation exacte
            quote = (
                "écritures rapides sans verrou bloquant"
                if retry_feedback
                else "citation inventée qui n'existe pas"
            )
            return [
                ExtractedClaimCandidate(
                    claim_text="SQLite WAL évite les verrous bloquants.",
                    claim_type=ClaimType.FACT,
                    evidence_quote=quote,
                )
            ]
        if "texte quelconque" in seg_text:
            return [
                ExtractedClaimCandidate(
                    claim_text="Fait inventé.",
                    claim_type=ClaimType.FACT,
                    evidence_quote="phrase totalement hallucinée",
                )
            ]
        if "trésorerie" in seg_text:
            return [
                ExtractedClaimCandidate(
                    claim_text="Maintenir 6 mois de trésorerie de sécurité.",
                    claim_type=ClaimType.DECISION,
                    evidence_quote="Garder 6 mois de trésorerie de sécurité.",
                )
            ]
        return []

    gateway = FakeLLMGateway(settings, _handler)
    embedder = DeterministicHashEmbedder(dim=64)
    report = run_sleep(svc, gateway=gateway, embedder=embedder)

    assert report.skipped_passages_only == 1
    assert report.proposed_claims == 2  # src_retry (1) + src_sens (1), src_bad rejeté
    assert report.quote_retries == 3  # 1 retry sur src_retry + 2 retries sur src_bad
    assert len(report.rejected_garbage) == 1
    assert report.rejected_garbage[0]["source_id"] == src_bad.source_id

    # Vérifie que le livre passages_only n'a jamais appelé le LLM mais répond en `passages`
    assert all(c["source_id"] != imported_book.source.source_id for c in gateway.calls)
    passages = search_memory(svc.db, "preuves brutes survivent", embedder, lane="passages")
    assert any(p.source_id == imported_book.source.source_id for p in passages)

    # Vérifie le routage amont non circulaire : `normal` -> deepseek, `sensitive` -> ollama
    normal_call = next(c for c in gateway.calls if c["source_id"] == src_retry.source_id)
    sens_call = next(c for c in gateway.calls if c["source_id"] == src_sens.source_id)
    assert normal_call["model_id"] == settings.llm_extract_model
    assert normal_call["route"] == DomainSensitivity.NORMAL
    assert sens_call["model_id"] == settings.llm_sensitive_model
    assert sens_call["route"] == DomainSensitivity.SENSITIVE

    # Vérifie le suivi `llm_usage` & `source_pipeline`
    with svc.db.session() as session:
        assert len(session.query(LLMUsageRow).all()) >= 4
        stage_row = session.get(SourcePipelineRow, (src_retry.source_id, "quote_verified"))
        assert stage_row is not None and stage_row.status == "done"

    # Deuxième run Sleep = idempotent (0 nouvel appel LLM)
    calls_before = len(gateway.calls)
    report2 = run_sleep(svc, gateway=gateway, embedder=embedder)
    assert len(gateway.calls) == calls_before
    assert report2.proposed_claims == 0

    svc.close()
