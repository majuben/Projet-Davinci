"""Embeddings multilingues FR/EN/Darija versionnés (`embedding_models`, §5.2 & §9)."""

import hashlib
import math
import re
import unicodedata
from typing import Protocol, runtime_checkable

from sqlalchemy import update

from brain.domain.ontology import ClockFn, format_utc_iso, utc_now
from brain.storage.database import DatabaseManager, EmbeddingModelRow

# Unicode-aware : inclut lettres latines, chiffres (Arabizi 3/7/9) et script arabe
_TOKEN_RE = re.compile(r"[^\W_]{2,}", re.UNICODE)
_HASH_STOPWORDS = frozenset(
    {
        "le", "la", "les", "un", "une", "des", "du", "de", "et", "ou", "en",
        "dans", "sur", "pour", "par", "avec", "sans", "est", "sont", "au", "aux",
        "ce", "cet", "cette", "ces", "qui", "que", "quoi", "quel", "quelle",
        "quels", "quelles", "comment", "pourquoi", "quand", "il", "elle", "on",
        "the", "an", "and", "or", "in", "of", "to", "for", "with",
        "is", "are", "was", "were", "what", "who", "how", "why", "when", "do",
        "dyal", "men", "had",
    }
)


def _fold_text(text: str) -> str:
    """Normalise en minuscules en retirant uniquement les diacritiques latins (préserve l'arabe)."""
    out_chars: list[str] = []
    for ch in unicodedata.normalize("NFKD", text.lower()):
        # Préserve les caractères non-combinants (lettres arabes, latines, chiffres)
        if not unicodedata.combining(ch):
            out_chars.append(ch)
    return "".join(out_chars)


def _l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0.0:
        return vec
    return [v / norm for v in vec]


@runtime_checkable
class Embedder(Protocol):
    """Contrat d'embedder versionné (local ONNX, API ou déterministe pour tests)."""

    @property
    def model_id(self) -> str: ...

    @property
    def name(self) -> str: ...

    @property
    def dim(self) -> int: ...

    def embed_passages(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class DeterministicHashEmbedder:
    """Embedder déterministe sans réseau (FR/EN/Arabe/Arabizi, L2) pour tests."""

    def __init__(self, dim: int = 128) -> None:
        if dim <= 0:
            raise ValueError("La dimension doit être > 0.")
        self._dim = dim
        self._model_id = f"hash:v1:{dim}"
        self._name = f"deterministic-hash-multilingual-{dim}"

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def name(self) -> str:
        return self._name

    @property
    def dim(self) -> int:
        return self._dim

    def _embed_one(self, text: str) -> list[float]:
        folded = _fold_text(text)
        raw_tokens = _TOKEN_RE.findall(folded)
        tokens = [t for t in raw_tokens if t not in _HASH_STOPWORDS] or raw_tokens
        features: list[str] = []
        for tok in tokens:
            features.append(f"w:{tok}")
            if len(tok) >= 4:
                for idx in range(len(tok) - 2):
                    features.append(f"g:{tok[idx : idx + 3]}")

        vec = [0.0] * self._dim
        for feat in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            bucket = int.from_bytes(digest[:4], "little") % self._dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[bucket] += sign
        return _l2_normalize(vec)

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed_one(text)


class FastEmbedder:
    """Embedder local ONNX multilingue via `fastembed` (lazy-loaded, asymétrique Qwen3)."""

    def __init__(
        self,
        model_name: str = "Qwen/Qwen3-Embedding-0.6B-Q",
        dim: int = 1024,
    ) -> None:
        self._name = model_name
        self._dim = dim
        self._model_id = f"fastembed:{model_name}"
        self._engine = None

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def name(self) -> str:
        return self._name

    @property
    def dim(self) -> int:
        return self._dim

    @property
    def is_loaded(self) -> bool:
        """Indique si le modèle ONNX a déjà été chargé en mémoire (lazy-loading)."""
        return self._engine is not None

    def _get_engine(self):
        if self._engine is None:
            from fastembed import TextEmbedding

            self._engine = TextEmbedding(model_name=self._name)
        return self._engine

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        """Encode des passages/documents via `passage_embed` (asymétrie Qwen3)."""
        if not texts:
            return []
        engine = self._get_engine()
        return [_l2_normalize([float(x) for x in vec]) for vec in engine.passage_embed(texts)]

    def embed_query(self, text: str) -> list[float]:
        """Encode une requête utilisateur via `query_embed` (asymétrie Qwen3)."""
        engine = self._get_engine()
        vec = next(iter(engine.query_embed(text)))
        return _l2_normalize([float(x) for x in vec])


def ensure_active_embedding_model(
    db: DatabaseManager,
    embedder: Embedder,
    *,
    clock: ClockFn = utc_now,
) -> str:
    """Enregistre le modèle actif dans `embedding_models` et crée les index FTS5/vec."""
    db.ensure_search_indexes(embedder.dim)
    now_iso = format_utc_iso(clock())
    with db.session() as session:
        session.execute(update(EmbeddingModelRow).values(active=0))
        existing = session.get(EmbeddingModelRow, embedder.model_id)
        if existing is None:
            session.add(
                EmbeddingModelRow(
                    embedding_model_id=embedder.model_id,
                    name=embedder.name,
                    dim=embedder.dim,
                    active=1,
                    created_at=now_iso,
                )
            )
        else:
            existing.active = 1
            existing.dim = embedder.dim
            existing.name = embedder.name
    return embedder.model_id
