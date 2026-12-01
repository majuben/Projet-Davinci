"""Machine à états épistémiques v1.2 (§10.1) : transitions & droits acteurs."""

from brain.domain.ontology import (
    ActorKind,
    AuthorVoice,
    BoxStatus,
    EpistemicClass,
    OntologyViolationError,
    RejectionKind,
    ReviewState,
    TensionStatus,
    TrustTier,
)

# Transitions autorisées pour `claims.review_state`
ALLOWED_REVIEW_STATE_TRANSITIONS: dict[ReviewState, frozenset[ReviewState]] = {
    ReviewState.SELF_AUTHORED: frozenset({ReviewState.REJECTED}),
    ReviewState.UNREVIEWED: frozenset({ReviewState.VALIDATED, ReviewState.REJECTED}),
    ReviewState.VALIDATED: frozenset({ReviewState.REJECTED}),
    # Réouverture AGM possible (§2.4) pour les claims réfutés vers `unreviewed` (ou `self_authored` pour user)
    ReviewState.REJECTED: frozenset({ReviewState.UNREVIEWED, ReviewState.SELF_AUTHORED}),
}

# Transitions autorisées pour `boxes.status`
ALLOWED_BOX_STATUS_TRANSITIONS: dict[BoxStatus, frozenset[BoxStatus]] = {
    BoxStatus.PROPOSED: frozenset(
        {BoxStatus.ACTIVE, BoxStatus.ARCHIVED, BoxStatus.DELETED, BoxStatus.PURGED}
    ),
    BoxStatus.ACTIVE: frozenset(
        {BoxStatus.COOLED, BoxStatus.ARCHIVED, BoxStatus.DELETED, BoxStatus.PURGED}
    ),
    BoxStatus.COOLED: frozenset(
        {BoxStatus.ACTIVE, BoxStatus.ARCHIVED, BoxStatus.DELETED, BoxStatus.PURGED}
    ),
    BoxStatus.ARCHIVED: frozenset({BoxStatus.ACTIVE, BoxStatus.DELETED, BoxStatus.PURGED}),
    BoxStatus.DELETED: frozenset({BoxStatus.PURGED}),
    BoxStatus.PURGED: frozenset(),
}

# Transitions autorisées pour `relations.tension_status`
ALLOWED_TENSION_TRANSITIONS: dict[TensionStatus, frozenset[TensionStatus]] = {
    TensionStatus.OPEN: frozenset(
        {
            TensionStatus.RESOLVED_KEEP_USER,
            TensionStatus.RESOLVED_ADOPT_NEW,
            TensionStatus.RESOLVED_COEXIST,
            TensionStatus.DEFERRED_INVESTIGATE,
        }
    ),
    TensionStatus.DEFERRED_INVESTIGATE: frozenset(
        {
            TensionStatus.OPEN,
            TensionStatus.RESOLVED_KEEP_USER,
            TensionStatus.RESOLVED_ADOPT_NEW,
            TensionStatus.RESOLVED_COEXIST,
        }
    ),
    TensionStatus.RESOLVED_KEEP_USER: frozenset(),
    TensionStatus.RESOLVED_ADOPT_NEW: frozenset(),
    TensionStatus.RESOLVED_COEXIST: frozenset(),
}


def assert_actor_may_resolve(actor_kind: ActorKind, may_resolve: bool, action: str) -> None:
    """Seuls les canaux humains autorisés (`may_resolve=True`, jamais MCP) peuvent valider/trancher."""
    if actor_kind != ActorKind.HUMAN_CHANNEL or not may_resolve:
        raise OntologyViolationError(
            f"Action '{action}' interdite pour actor_kind='{actor_kind.value}' (may_resolve={may_resolve}) : "
            "réservée à un canal humain hors MCP."
        )


def validate_claim_proposal(
    *,
    actor_kind: ActorKind,
    segment_voice: AuthorVoice,
    claim_voice: AuthorVoice,
    review_state: ReviewState,
    epistemic_class: EpistemicClass,
    trust_tier: TrustTier,
) -> None:
    """Applique les invariants de proposition d'un claim (§2.2, §2.8, §5.3)."""
    if claim_voice != segment_voice:
        raise OntologyViolationError(
            f"La voix du claim ('{claim_voice.value}') doit être dérivée du segment ('{segment_voice.value}')."
        )

    if claim_voice == AuthorVoice.USER and review_state == ReviewState.UNREVIEWED and actor_kind == ActorKind.HUMAN_CHANNEL:
        raise OntologyViolationError(
            "Une écriture directe sur canal humain avec voix 'user' doit être 'self_authored'."
        )

    if claim_voice == AuthorVoice.AUGMENTED and review_state == ReviewState.SELF_AUTHORED:
        raise OntologyViolationError(
            "Un claim de voix 'augmented' ne peut jamais avoir review_state='self_authored'."
        )

    # Un acteur non humain (agent, mcp_client, sleep_worker, hook) ne propose que `unreviewed`
    if actor_kind != ActorKind.HUMAN_CHANNEL and review_state != ReviewState.UNREVIEWED:
        raise OntologyViolationError(
            f"Un acteur '{actor_kind.value}' ne peut proposer que des claims 'unreviewed' (reçu '{review_state.value}')."
        )

    # Anti-auto-citation (§2.8) : une source `agent_submitted` ne soutient que des claims `exploratory`
    if trust_tier == TrustTier.AGENT_SUBMITTED and epistemic_class != EpistemicClass.EXPLORATORY:
        raise OntologyViolationError(
            "Une source 'agent_submitted' ne peut soutenir que des claims 'exploratory' (anti-auto-citation)."
        )


def validate_review_transition(
    current: ReviewState,
    target: ReviewState,
    *,
    rejection_kind: RejectionKind | None = None,
    refutation_rationale: str | None = None,
) -> None:
    """Vérifie une transition de `review_state` et les contraintes de rejet/réouverture."""
    if target not in ALLOWED_REVIEW_STATE_TRANSITIONS[current]:
        raise OntologyViolationError(
            f"Transition de review_state interdite : '{current.value}' -> '{target.value}'."
        )
    if target == ReviewState.REJECTED:
        if rejection_kind is None:
            raise OntologyViolationError(
                "Un passage à 'rejected' exige un `rejection_kind` ('garbage' ou 'refuted')."
            )
        if rejection_kind == RejectionKind.REFUTED and (
            refutation_rationale is None or not refutation_rationale.strip()
        ):
            raise OntologyViolationError(
                "Un rejet 'refuted' (voie No-Go) exige un `refutation_rationale` non vide."
            )


def validate_claim_reopen(
    current_state: ReviewState,
    rejection_kind: RejectionKind | None,
    voice: AuthorVoice,
    target_state: ReviewState,
) -> None:
    """Vérifie la réouverture AGM d'un claim réfuté (§2.4)."""
    if current_state != ReviewState.REJECTED:
        raise OntologyViolationError("Seul un claim 'rejected' peut être réouvert.")
    if rejection_kind != RejectionKind.REFUTED:
        raise OntologyViolationError("Seul un claim rejeté comme 'refuted' peut être réouvert.")
    expected_target = (
        ReviewState.SELF_AUTHORED if voice == AuthorVoice.USER else ReviewState.UNREVIEWED
    )
    if target_state != expected_target:
        raise OntologyViolationError(
            f"Réouverture d'un claim '{voice.value}' attend '{expected_target.value}', reçu '{target_state.value}'."
        )


def validate_box_transition(current: BoxStatus, target: BoxStatus) -> None:
    """Vérifie qu'une transition de `boxes.status` est permise."""
    if target not in ALLOWED_BOX_STATUS_TRANSITIONS[current]:
        raise OntologyViolationError(
            f"Transition de statut de Box interdite : '{current.value}' -> '{target.value}'."
        )


def validate_tension_transition(current: TensionStatus, target: TensionStatus) -> None:
    """Vérifie qu'une transition de `tension_status` est permise."""
    if target not in ALLOWED_TENSION_TRANSITIONS[current]:
        raise OntologyViolationError(
            f"Transition de tension interdite : '{current.value}' -> '{target.value}'."
        )
