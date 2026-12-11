"""Monitoring Agent (Lead / Shared).

Records terminal audit events and ResolutionFeedback for completed, rejected,
or needs_review agent runs.
"""

from typing import Any
from sqlalchemy.orm import Session
from app.db.models import ResolutionFeedback
from app.agents.state import StockSentinelGraphState
from app.agents.audit import new_id, record_execution_event, utc_now


def record_agent_feedback(
    db: Session,
    *,
    agent_run_id: str,
    finding_id: str,
    outcome: str,
    actor: str = "monitoring_agent",
    task_id: str | None = None,
    recovered_units: int = 0,
    recovered_revenue_inr: float = 0.0,
    notes: str | None = None,
) -> ResolutionFeedback:
    """Persists ResolutionFeedback and logs a terminal audit event."""
    fb = ResolutionFeedback(
        feedback_id=new_id("fbk"),
        agent_run_id=agent_run_id,
        finding_id=finding_id,
        task_id=task_id,
        outcome=outcome,
        recovered_units=max(0, recovered_units),
        recovered_revenue_inr=max(0.0, recovered_revenue_inr),
        actor=actor,
        notes=notes,
        created_at=utc_now(),
    )
    db.add(fb)
    db.commit()
    db.refresh(fb)
    return fb


def monitoring_agent_node(state: StockSentinelGraphState, db: Session) -> dict[str, Any]:
    """LangGraph terminal node: records outcome feedback and terminal audit event."""
    finding_id = state["finding_id"]
    agent_run_id = state["agent_run_id"]
    status = state.get("status", "completed")
    task_status = state.get("task_status")
    handoff = state.get("monitoring_handoff") or {}
    failure_reason = state.get("failure_reason") or handoff.get("failure_reason")
    outcome_notes = state.get("outcome_notes") or handoff.get("outcome_notes")

    if status == "rejected":
        outcome = "rejected_by_human"
    elif status == "needs_review":
        outcome = "needs_review"
    elif status == "failed" or task_status in ("failed", "blocked"):
        outcome = "unresolved"
        status = "failed"
    else:
        outcome = "resolved_phantom"
        status = "completed"

    notes = outcome_notes or f"Terminal state recorded by monitoring_agent: {status}"
    if failure_reason:
        notes = f"{notes} | Failure reason: {failure_reason}"

    fb = record_agent_feedback(
        db,
        agent_run_id=agent_run_id,
        finding_id=finding_id,
        outcome=outcome,
        task_id=state.get("task_id"),
        recovered_revenue_inr=float(state.get("estimated_recovery_inr", 0.0)) if outcome == "resolved_phantom" else 0.0,
        notes=notes,
    )

    record_execution_event(
        db,
        finding_id=finding_id,
        agent_run_id=agent_run_id,
        task_id=state.get("task_id"),
        approval_id=state.get("approval_id"),
        actor="monitoring_agent",
        event_type="terminal_audit",
        state_before=state.get("status"),
        state_after=status,
        tool_result_summary=f"feedback_id={fb.feedback_id}, outcome={outcome}, is_simulated={state.get('is_simulated', True)}",
        failure_reason=failure_reason,
    )

    return {
        "current_node": "monitoring_agent",
        "status": status,
        "feedback_id": fb.feedback_id,
        "resolution_outcome": outcome,
        "failure_reason": failure_reason,
    }
