"""Shared LangGraph State definition for StockSentinel AI 2.0.

All agents read and return partial updates to this shared state.
"""

from typing import Any, TypedDict


class StockSentinelGraphState(TypedDict, total=False):
    # Core identifiers
    agent_run_id: str
    finding_id: str
    actor: str
    actor_role: str

    # Lifecycle tracking
    status: str  # running, awaiting_approval, approved, rejected, completed, needs_review, failed
    current_node: str
    failure_reason: str | None

    # Investigation Agent (Mohan) outputs
    finding_context: dict[str, Any]
    evidence_summary: dict[str, Any]
    root_cause_hypothesis: str
    investigation_confidence: float
    sufficient_evidence: bool
    retrieval_attempts: int
    investigation_report_id: str | None

    # Decision Agent outputs
    recommendation_id: str | None
    recommended_action: str
    rationale: str
    estimated_recovery_inr: float
    priority_score: float
    requires_human_approval: bool

    # Human Approval Gateway
    approval_id: str | None
    approval_decision: str  # pending, approved, rejected, MODIFIED
    approval_actor: str | None
    approval_notes: str | None
    manager_notes: str | None
    override_parameters: dict[str, Any] | None

    # Operations Agent (Dhanush) outputs
    task_id: str | None
    task_status: str
    simulation_summary: str | None
    simulation_profile: str | None
    is_simulated: bool
    outcome_notes: str | None
    monitoring_handoff: dict[str, Any] | None

    # Monitoring Agent outputs
    feedback_id: str | None
    resolution_outcome: str | None
