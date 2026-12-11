"""Operations Agent (Owned by Dhanush).

Creates and updates simulated operational tasks (e.g. cycle counts, shelf audits)
ONLY after human approval. Never mutates DailyRecord stock/sales or financial figures.
"""

from typing import Any
from sqlalchemy.orm import Session
from app.db.models import OperationalTask
from app.agents.state import StockSentinelGraphState
from app.agents.audit import new_id, record_execution_event, utc_now


ALLOWED_TASK_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"in_progress", "completed", "cancelled", "failed"},
    "in_progress": {"completed", "cancelled", "failed"},
    "completed": set(),
    "cancelled": set(),
    "failed": set(),
}


def update_task_status(
    db: Session,
    *,
    task_id: str,
    new_status: str,
    actor: str,
    notes: str | None = None,
) -> OperationalTask:
    """Validates and applies a task status transition with full audit logging."""
    task = db.query(OperationalTask).filter(OperationalTask.task_id == task_id).first()
    if not task:
        raise LookupError(f"OperationalTask '{task_id}' not found.")

    allowed = ALLOWED_TASK_TRANSITIONS.get(task.status, set())
    if new_status not in allowed:
        raise ValueError(f"Invalid task transition '{task.status}' -> '{new_status}'.")

    prev_status = task.status
    task.status = new_status
    if notes:
        task.simulation_summary = f"{task.simulation_summary or ''} | {notes}".strip(" |")
    task.updated_at = utc_now()
    db.commit()
    db.refresh(task)

    record_execution_event(
        db,
        finding_id=task.finding_id,
        agent_run_id=task.agent_run_id,
        task_id=task.task_id,
        actor=actor,
        event_type="task_update",
        state_before=prev_status,
        state_after=new_status,
        tool_input_summary=f"task_id={task_id}, new_status={new_status}",
        tool_result_summary=f"status={new_status}",
    )
    return task


def operations_agent_node(state: StockSentinelGraphState, db: Session) -> dict[str, Any]:
    """LangGraph node: dispatches a simulated OperationalTask after human approval."""
    finding_id = state["finding_id"]
    agent_run_id = state["agent_run_id"]
    action_type = state.get("recommended_action", "shelf_audit_and_cycle_count")

    task_id = new_id("tsk")
    sim_summary = f"[SIMULATION] Dispatched {action_type} for finding {finding_id} (no ledger mutation)."
    task = OperationalTask(
        task_id=task_id,
        agent_run_id=agent_run_id,
        finding_id=finding_id,
        action_type=action_type,
        assigned_role="store_associate",
        status="pending",
        simulation_summary=sim_summary,
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    db.add(task)
    db.commit()

    record_execution_event(
        db,
        finding_id=finding_id,
        agent_run_id=agent_run_id,
        task_id=task_id,
        approval_id=state.get("approval_id"),
        actor="operations_agent",
        event_type="node_transition",
        state_before=state.get("status", "approved"),
        state_after="completed",
        tool_input_summary=f"action_type={action_type}",
        tool_result_summary=f"task_id={task_id} (simulated)",
    )

    return {
        "current_node": "operations_agent",
        "status": "completed",
        "task_id": task_id,
        "task_status": "pending",
        "simulation_summary": sim_summary,
    }
