"""Module de récupération hybride (FTS5 + sqlite-vec + RRF) et embeddings versionnés."""

from brain.retrieval.embedder import (
    DeterministicHashEmbedder,
    Embedder,
    FastEmbedder,
    ensure_active_embedding_model,
)
from brain.retrieval.hybrid_search import (
    ClaimSearchHit,
    PassageSearchHit,
    SearchFilters,
    index_all_claims,
    index_claim,
    index_source_chunks,
    search_memory,
)
from brain.retrieval.working_memory import (
    ValidationPromptItem,
    WorkingMemoryClaimItem,
    WorkingMemoryPassageItem,
    WorkingMemoryResult,
    WorkingMemoryTensionItem,
    assemble_working_memory,
)

__all__ = [
    "ClaimSearchHit",
    "DeterministicHashEmbedder",
    "Embedder",
    "FastEmbedder",
    "PassageSearchHit",
    "SearchFilters",
    "ValidationPromptItem",
    "WorkingMemoryClaimItem",
    "WorkingMemoryPassageItem",
    "WorkingMemoryResult",
    "WorkingMemoryTensionItem",
    "assemble_working_memory",
    "ensure_active_embedding_model",
    "index_all_claims",
    "index_claim",
    "index_source_chunks",
    "search_memory",
]
