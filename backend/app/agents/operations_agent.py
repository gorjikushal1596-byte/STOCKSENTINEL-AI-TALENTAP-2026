"""Operations Agent (Owned by Dhanush).

Creates and updates simulated operational tasks (e.g. cycle counts, shelf audits)
ONLY after human approval, supporting manager modification overrides from the
Human Approval Gateway, deterministic simulation scenarios, and clean state
handoffs to the Monitoring Agent.
Never mutates DailyRecord stock/sales or financial figures.
"""

import json
from typing import Any
from sqlalchemy.orm import Session

from app.adapters.simulation_adapter import (
    SimulationOutcome,
    normalize_simulation_profile,
    run_simulation_scenario,
)
from app.agents.audit import new_id, record_execution_event, utc_now
from app.agents.state import StockSentinelGraphState
from app.db.models import Approval, Finding, OperationalTask, Recommendation


ALLOWED_TASK_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"in_progress", "completed", "cancelled", "failed", "blocked"},
    "in_progress": {"completed", "cancelled", "failed", "blocked"},
    "completed": set(),
    "cancelled": set(),
    "failed": set(),
    "blocked": set(),
}

_STATUS_ALIASES: dict[str, str] = {
    "open": "pending",
    "pending": "pending",
    "in_progress": "in_progress",
    "completed": "completed",
    "cancelled": "cancelled",
    "failed": "failed",
    "blocked": "blocked",
}


def normalize_task_status(status: str) -> str:
    """Normalizes UI/API task statuses (e.g. OPEN, IN_PROGRESS, COMPLETED, FAILED)."""
    key = (status or "").strip().lower()
    if key in _STATUS_ALIASES:
        return _STATUS_ALIASES[key]
    raise ValueError(f"Unsupported task status '{status}'.")


def build_monitoring_handoff(
    task: OperationalTask,
    *,
    approval_id: str | None = None,
) -> dict[str, Any]:
    """Constructs the structured handoff payload required by the Monitoring Agent."""
    return {
        "task_id": task.task_id,
        "finding_id": task.finding_id,
        "agent_run_id": task.agent_run_id,
        "approval_id": approval_id,
        "task_status": task.status,
        "outcome_notes": task.outcome_notes,
        "is_simulated": True,
        "failure_reason": task.failure_reason,
        "simulation_profile": task.simulation_profile,
    }


def _extract_manager_overrides(
    db: Session,
    state: StockSentinelGraphState,
) -> tuple[Approval | None, Recommendation | None, dict[str, Any], dict[str, Any]]:
    """Loads Approval/Recommendation and resolves manager modification overrides."""
    agent_run_id = state["agent_run_id"]
    approval_id = state.get("approval_id")
    recommendation_id = state.get("recommendation_id")

    approval = (
        db.query(Approval).filter(Approval.approval_id == approval_id).first()
        if approval_id
        else db.query(Approval).filter(Approval.agent_run_id == agent_run_id).first()
    )
    rec = (
        db.query(Recommendation).filter(Recommendation.recommendation_id == recommendation_id).first()
        if recommendation_id
        else db.query(Recommendation).filter(Recommendation.agent_run_id == agent_run_id).first()
    )

    original_defaults: dict[str, Any] = {
        "action_type": rec.recommended_action if rec else state.get("recommended_action", "shelf_audit_and_cycle_count"),
        "instructions": rec.rationale if rec else state.get("rationale", "Verify shelf stock and perform cycle count."),
        "location": "sales_floor",
        "assigned_role": "store_associate",
    }

    override_params: dict[str, Any] = {}
    if approval and approval.override_parameters_json:
        try:
            parsed = json.loads(approval.override_parameters_json)
            if isinstance(parsed, dict):
                override_params.update(parsed)
        except (json.JSONDecodeError, TypeError) as exc:
            if (approval.decision or "").upper() == "MODIFIED":
                raise ValueError(f"Approval '{approval.approval_id}' has invalid override_parameters_json.") from exc
    if isinstance(state.get("override_parameters"), dict):
        override_params.update(state["override_parameters"] or {})

    manager_notes = (
        (approval.manager_notes if approval else None)
        or state.get("manager_notes")
        or (approval.notes if approval and (approval.decision or "").upper() == "MODIFIED" else None)
        or state.get("approval_notes")
    )

    is_modified = bool(
        (approval and ((approval.decision or "").upper() == "MODIFIED" or approval.manager_notes or override_params))
        or ((state.get("approval_decision") or "").upper() == "MODIFIED")
        or state.get("manager_notes")
        or override_params
    )

    final_params = dict(original_defaults)
    if is_modified:
        if override_params.get("action_type") or override_params.get("task_scope"):
            final_params["action_type"] = str(override_params.get("action_type") or override_params.get("task_scope"))
        if override_params.get("location"):
            final_params["location"] = str(override_params["location"])
        if override_params.get("assigned_role") or override_params.get("assigned_to"):
            final_params["assigned_role"] = str(override_params.get("assigned_role") or override_params.get("assigned_to"))
        if override_params.get("instructions"):
            final_params["instructions"] = str(override_params["instructions"])
        elif manager_notes:
            final_params["instructions"] = str(manager_notes)

        if manager_notes and override_params.get("instructions"):
            final_params["instructions"] = f"{override_params['instructions']} | Manager note: {manager_notes}"

    final_params["is_modified"] = is_modified
    if override_params.get("simulation_profile"):
        final_params["simulation_profile"] = str(override_params["simulation_profile"])
    elif state.get("simulation_profile"):
        final_params["simulation_profile"] = str(state["simulation_profile"])

    return approval, rec, original_defaults, final_params


def create_inspection_task(
    db: Session,
    *,
    agent_run_id: str,
    finding_id: str,
    action_type: str,
    assigned_role: str = "store_associate",
    instructions: str | None = None,
    location: str = "sales_floor",
    simulation_profile: str | None = None,
) -> OperationalTask:
    """Write tool: creates a simulated OperationalTask without mutating inventory stock tables."""
    task_id = new_id("tsk")
    canonical_profile = normalize_simulation_profile(simulation_profile) if simulation_profile else "default"
    sim_summary = f"[SIMULATION] Dispatched {action_type} at {location} for finding {finding_id} (no ledger mutation)."

    task = OperationalTask(
        task_id=task_id,
        agent_run_id=agent_run_id,
        finding_id=finding_id,
        action_type=action_type,
        assigned_role=assigned_role,
        status="pending",
        instructions=instructions,
        location=location,
        is_simulated=True,
        simulation_profile=canonical_profile,
        simulation_summary=sim_summary,
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


def execute_task_simulation(
    db: Session,
    *,
    task: OperationalTask,
    simulation_profile: str,
    actor: str = "simulation_adapter",
    approval_id: str | None = None,
) -> tuple[OperationalTask, SimulationOutcome]:
    """Runs the simulation scenario engine against an OperationalTask and persists audit events."""
    finding = db.query(Finding).filter(Finding.finding_id == task.finding_id).first()
    ledger_count = int(finding.recorded_stock) if finding else 0

    outcome = run_simulation_scenario(
        simulation_profile,
        finding_id=task.finding_id,
        ledger_count=ledger_count,
        location=task.location,
        action_type=task.action_type,
        instructions=task.instructions,
    )

    prev_status = task.status
    task.status = outcome.task_status
    task.is_simulated = True
    task.simulation_profile = outcome.simulation_profile
    task.outcome_notes = outcome.outcome_notes
    task.failure_reason = outcome.failure_reason
    task.simulation_summary = outcome.simulation_summary
    task.updated_at = utc_now()
    db.commit()
    db.refresh(task)

    record_execution_event(
        db,
        finding_id=task.finding_id,
        agent_run_id=task.agent_run_id,
        task_id=task.task_id,
        approval_id=approval_id,
        actor=actor,
        event_type="simulation_execution",
        state_before=prev_status,
        state_after=task.status,
        tool_input_summary=json.dumps(
            {
                "simulation_profile": outcome.simulation_profile,
                "location": outcome.location_checked,
                "ledger_count": outcome.ledger_count,
                "is_simulated": True,
            }
        ),
        tool_result_summary=json.dumps(
            {
                "task_status": outcome.task_status,
                "outcome_code": outcome.outcome_code,
                "physical_count": outcome.physical_count,
                "discrepancy_detected": outcome.discrepancy_detected,
                "barcode_issue_flagged": outcome.barcode_issue_flagged,
                "is_simulated": True,
            }
        ),
        failure_reason=outcome.failure_reason,
    )
    return task, outcome


def update_task_status(
    db: Session,
    *,
    task_id: str,
    new_status: str,
    actor: str,
    notes: str | None = None,
    outcome_notes: str | None = None,
    failure_reason: str | None = None,
    simulation_profile: str | None = None,
) -> OperationalTask:
    """Validates and applies a task status transition with full audit logging."""
    task = db.query(OperationalTask).filter(OperationalTask.task_id == task_id).first()
    if not task:
        raise LookupError(f"OperationalTask '{task_id}' not found.")

    if simulation_profile:
        task, _ = execute_task_simulation(
            db,
            task=task,
            simulation_profile=simulation_profile,
            actor=actor,
        )
        return task

    normalized = normalize_task_status(new_status)
    allowed = ALLOWED_TASK_TRANSITIONS.get(task.status, set())
    if normalized not in allowed:
        raise ValueError(f"Invalid task transition '{task.status}' -> '{normalized}'.")

    prev_status = task.status
    task.status = normalized
    task.is_simulated = True
    if outcome_notes:
        task.outcome_notes = outcome_notes
    elif notes and normalized in ("completed", "failed", "blocked"):
        task.outcome_notes = notes
    if failure_reason:
        task.failure_reason = failure_reason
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
        state_after=normalized,
        tool_input_summary=json.dumps(
            {
                "task_id": task_id,
                "new_status": normalized,
                "is_simulated": True,
                "simulation_profile": task.simulation_profile,
            }
        ),
        tool_result_summary=json.dumps(
            {
                "status": normalized,
                "outcome_notes": task.outcome_notes,
                "is_simulated": True,
            }
        ),
        failure_reason=task.failure_reason,
    )
    return task


def operations_agent_node(state: StockSentinelGraphState, db: Session) -> dict[str, Any]:
    """LangGraph node: ingests manager overrides, creates task, and prepares Monitoring handoff."""
    finding_id = state["finding_id"]
    agent_run_id = state["agent_run_id"]
    approval, _rec, original_defaults, final_params = _extract_manager_overrides(db, state)
    approval_id = approval.approval_id if approval else state.get("approval_id")
    requested_profile = final_params.get("simulation_profile")

    task = create_inspection_task(
        db,
        agent_run_id=agent_run_id,
        finding_id=finding_id,
        action_type=final_params["action_type"],
        assigned_role=final_params["assigned_role"],
        instructions=final_params["instructions"],
        location=final_params["location"],
        simulation_profile=requested_profile,
    )

    record_execution_event(
        db,
        finding_id=finding_id,
        agent_run_id=agent_run_id,
        task_id=task.task_id,
        approval_id=approval_id,
        actor="operations_agent",
        event_type="node_transition",
        state_before=state.get("status", "approved"),
        state_after="completed" if not requested_profile else task.status,
        tool_input_summary=json.dumps(
            {
                "original_recommendation": original_defaults,
                "manager_modified": final_params["is_modified"],
                "approval_status": approval.decision if approval else state.get("approval_decision"),
            }
        ),
        tool_result_summary=json.dumps(
            {
                "task_id": task.task_id,
                "final_task_parameters": {
                    "action_type": task.action_type,
                    "assigned_role": task.assigned_role,
                    "location": task.location,
                    "instructions": task.instructions,
                },
                "is_simulated": True,
                "simulation_profile": task.simulation_profile,
            }
        ),
    )

    if requested_profile:
        task, _outcome = execute_task_simulation(
            db,
            task=task,
            simulation_profile=requested_profile,
            actor="operations_agent",
            approval_id=approval_id,
        )

    handoff = build_monitoring_handoff(task, approval_id=approval_id)
    node_terminal_status = "failed" if task.status in ("failed", "blocked") else "completed"

    return {
        "current_node": "operations_agent",
        "status": node_terminal_status,
        "task_id": task.task_id,
        "task_status": task.status,
        "is_simulated": True,
        "simulation_profile": task.simulation_profile,
        "simulation_summary": task.simulation_summary,
        "outcome_notes": task.outcome_notes,
        "failure_reason": task.failure_reason,
        "monitoring_handoff": handoff,
    }
