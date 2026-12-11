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

    if status == "rejected":
        outcome = "rejected_by_human"
    elif status == "needs_review":
        outcome = "needs_review"
    else:
        outcome = "resolved_phantom"
        status = "completed"

    fb = record_agent_feedback(
        db,
        agent_run_id=agent_run_id,
        finding_id=finding_id,
        outcome=outcome,
        task_id=state.get("task_id"),
        recovered_revenue_inr=float(state.get("estimated_recovery_inr", 0.0)) if outcome == "resolved_phantom" else 0.0,
        notes=f"Terminal state recorded by monitoring_agent: {status}",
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
        tool_result_summary=f"feedback_id={fb.feedback_id}, outcome={outcome}",
    )

    return {
        "current_node": "monitoring_agent",
        "status": status,
        "feedback_id": fb.feedback_id,
        "resolution_outcome": outcome,
    }
