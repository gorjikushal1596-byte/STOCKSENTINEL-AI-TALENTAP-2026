"""Human Approval Gateway (Lead / Shared).

Enforces human-in-the-loop approval before any operational task is dispatched.
Validates actor roles and state transitions.
"""

from typing import Any
from sqlalchemy.orm import Session
from app.db.models import Approval, AgentRun
from app.agents.state import StockSentinelGraphState
from app.agents.audit import new_id, record_execution_event, utc_now


ALLOWED_APPROVAL_ROLES = {"store_manager", "regional_lead", "operations_admin"}


def approve_action(
    db: Session,
    *,
    agent_run_id: str,
    decision: str,
    actor: str,
    actor_role: str,
    notes: str | None = None,
) -> Approval:
    """Validates role & state, records Approval, and updates AgentRun status."""
    if actor_role not in ALLOWED_APPROVAL_ROLES:
        raise PermissionError(f"Actor role '{actor_role}' is not authorized to approve or reject actions.")
    if decision not in ("approved", "rejected", "modified"):
        raise ValueError(f"Invalid approval decision '{decision}'. Must be 'approved', 'rejected', or 'modified'.")

    run = db.query(AgentRun).filter(AgentRun.agent_run_id == agent_run_id).first()
    if not run:
        raise LookupError(f"AgentRun '{agent_run_id}' not found.")
    if run.status != "awaiting_approval":
        raise ValueError(f"AgentRun '{agent_run_id}' is in state '{run.status}', expected 'awaiting_approval'.")

    approval = Approval(
        approval_id=new_id("apr"),
        agent_run_id=agent_run_id,
        finding_id=run.finding_id,
        decision=decision,
        actor=actor,
        actor_role=actor_role,
        notes=notes,
        decided_at=utc_now(),
        created_at=utc_now(),
    )
    db.add(approval)

    prev_status = run.status
    run.status = decision
    run.current_node = "human_approval_gateway"
    run.updated_at = utc_now()
    db.commit()
    db.refresh(approval)

    record_execution_event(
        db,
        finding_id=run.finding_id,
        agent_run_id=agent_run_id,
        approval_id=approval.approval_id,
        actor=actor,
        event_type="approval_decision",
        state_before=prev_status,
        state_after=decision,
        tool_input_summary=f"role={actor_role}, decision={decision}",
        tool_result_summary=f"approval_id={approval.approval_id}",
    )
    return approval


def human_approval_gateway_node(state: StockSentinelGraphState, db: Session) -> dict[str, Any]:
    """LangGraph node: checks persisted approval decision at resume time."""
    decision = state.get("approval_decision", "pending")
    return {
        "current_node": "human_approval_gateway",
        "status": decision if decision in ("approved", "rejected", "modified") else "awaiting_approval",
    }
