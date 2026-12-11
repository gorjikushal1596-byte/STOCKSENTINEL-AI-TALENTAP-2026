"""Human Approval Gateway (Lead / Shared).

Enforces human-in-the-loop approval before any operational task is dispatched.
Validates actor roles and state transitions.
"""

import json
from typing import Any
from sqlalchemy.orm import Session
from app.db.models import Approval, AgentRun
from app.agents.state import StockSentinelGraphState
from app.agents.audit import new_id, record_execution_event, utc_now


ALLOWED_APPROVAL_ROLES = {"store_manager", "regional_lead", "operations_admin"}


def _normalize_decision(decision: str) -> str:
    norm = (decision or "").strip().lower()
    if norm == "modified":
        return "MODIFIED"
    if norm in ("approved", "rejected"):
        return norm
    raise ValueError(f"Invalid approval decision '{decision}'. Must be 'approved', 'rejected', or 'MODIFIED'.")


def approve_action(
    db: Session,
    *,
    agent_run_id: str,
    decision: str,
    actor: str,
    actor_role: str,
    notes: str | None = None,
    manager_notes: str | None = None,
    override_parameters: dict[str, Any] | None = None,
) -> Approval:
    """Validates role & state, records Approval, and updates AgentRun status."""
    if actor_role not in ALLOWED_APPROVAL_ROLES:
        raise PermissionError(f"Actor role '{actor_role}' is not authorized to approve or reject actions.")
    norm_decision = _normalize_decision(decision)

    run = db.query(AgentRun).filter(AgentRun.agent_run_id == agent_run_id).first()
    if not run:
        raise LookupError(f"AgentRun '{agent_run_id}' not found.")
    if run.status != "awaiting_approval":
        raise ValueError(f"AgentRun '{agent_run_id}' is in state '{run.status}', expected 'awaiting_approval'.")

    approval = Approval(
        approval_id=new_id("apr"),
        agent_run_id=agent_run_id,
        finding_id=run.finding_id,
        decision=norm_decision,
        actor=actor,
        actor_role=actor_role,
        notes=notes,
        manager_notes=manager_notes,
        override_parameters_json=json.dumps(override_parameters) if override_parameters else None,
        decided_at=utc_now(),
        created_at=utc_now(),
    )
    db.add(approval)

    prev_status = run.status
    run.status = norm_decision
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
        state_after=norm_decision,
        tool_input_summary=json.dumps(
            {
                "role": actor_role,
                "decision": norm_decision,
                "has_overrides": bool(override_parameters or manager_notes),
            }
        ),
        tool_result_summary=f"approval_id={approval.approval_id}",
    )
    return approval


def human_approval_gateway_node(state: StockSentinelGraphState, db: Session) -> dict[str, Any]:
    """LangGraph node: verifies persisted Approval decision in DB at resume time."""
    run_id = state.get("agent_run_id")
    persisted = (
        db.query(Approval)
        .filter(Approval.agent_run_id == run_id)
        .order_by(Approval.created_at.desc())
        .first()
        if run_id
        else None
    )
    decision = persisted.decision if persisted else state.get("approval_decision", "pending")
    norm = (decision or "").strip().lower()
    return {
        "current_node": "human_approval_gateway",
        "approval_decision": decision,
        "approval_id": persisted.approval_id if persisted else state.get("approval_id"),
        "status": decision if norm in ("approved", "rejected", "modified") else "awaiting_approval",
    }
