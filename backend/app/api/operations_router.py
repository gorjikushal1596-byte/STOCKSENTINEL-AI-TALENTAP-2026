"""Operations REST API & Event Handoff Router (Owned by Dhanush).

Exposes task lifecycle updates (`POST /api/tasks/{task_id}/update-status`)
and sequential audit timelines (`GET /api/tasks/{task_id}/timeline`) for the
Command Center UI, along with structured Monitoring Agent handoff payloads.
"""

from datetime import datetime
from typing import Any
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.agents.operations_agent import build_monitoring_handoff, update_task_status
from app.db.database import get_db
from app.db.models import Approval, ExecutionEvent, OperationalTask
from app.schemas.agent import ExecutionEventSchema, OperationalTaskSchema, TaskUpdateRequest


router = APIRouter(prefix="/api", tags=["operations-2.0"])


class TaskUpdateResponse(BaseModel):
    task: OperationalTaskSchema
    is_simulated: bool = True
    simulation_profile: str
    monitoring_handoff: dict[str, Any]


class TimelineEntry(BaseModel):
    stage: str
    event_id: str | None = None
    event_type: str
    actor: str
    state_before: str | None = None
    state_after: str | None = None
    tool_input_summary: str | None = None
    tool_result_summary: str | None = None
    failure_reason: str | None = None
    is_simulated: bool = True
    timestamp: datetime


class TaskTimelineResponse(BaseModel):
    task_id: str
    agent_run_id: str
    finding_id: str
    approval_id: str | None = None
    current_status: str
    is_simulated: bool = True
    simulation_profile: str
    monitoring_handoff: dict[str, Any]
    timeline: list[TimelineEntry] = Field(default_factory=list)
    events: list[ExecutionEventSchema] = Field(default_factory=list)


def _to_task_schema(task: OperationalTask) -> OperationalTaskSchema:
    return OperationalTaskSchema(
        task_id=task.task_id,
        agent_run_id=task.agent_run_id,
        finding_id=task.finding_id,
        action_type=task.action_type,
        assigned_role=task.assigned_role,
        status=task.status,  # type: ignore
        instructions=task.instructions,
        location=task.location,
        is_simulated=bool(task.is_simulated if task.is_simulated is not None else True),
        simulation_profile=task.simulation_profile or "default",
        outcome_notes=task.outcome_notes,
        failure_reason=task.failure_reason,
        simulation_summary=task.simulation_summary,
        created_at=task.created_at,
        updated_at=task.updated_at,
    )


@router.post("/tasks/{task_id}/update-status", response_model=TaskUpdateResponse)
def update_task_lifecycle_status(
    task_id: str,
    payload: TaskUpdateRequest,
    db: Session = Depends(get_db),
):
    """Receives task progress updates (OPEN -> IN_PROGRESS -> COMPLETED / FAILED) or simulation triggers."""
    try:
        task = update_task_status(
            db,
            task_id=task_id,
            new_status=payload.status,
            actor=payload.actor,
            notes=payload.notes,
            outcome_notes=payload.outcome_notes,
            failure_reason=payload.failure_reason,
            simulation_profile=payload.simulation_profile,
        )
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    approval = db.query(Approval).filter(Approval.agent_run_id == task.agent_run_id).first()
    handoff = build_monitoring_handoff(
        task,
        approval_id=approval.approval_id if approval else None,
    )

    return TaskUpdateResponse(
        task=_to_task_schema(task),
        is_simulated=True,
        simulation_profile=task.simulation_profile or "default",
        monitoring_handoff=handoff,
    )


@router.get("/tasks/{task_id}/timeline", response_model=TaskTimelineResponse)
def get_task_timeline(task_id: str, db: Session = Depends(get_db)):
    """Returns sequential timeline of task creation, approval, simulation execution, and outcome events."""
    task = db.query(OperationalTask).filter(OperationalTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail=f"OperationalTask '{task_id}' not found.")

    approval = db.query(Approval).filter(Approval.agent_run_id == task.agent_run_id).first()
    events = (
        db.query(ExecutionEvent)
        .filter(
            ExecutionEvent.agent_run_id == task.agent_run_id,
            or_(
                ExecutionEvent.task_id == task.task_id,
                ExecutionEvent.approval_id == (approval.approval_id if approval else None),
                ExecutionEvent.event_type.in_(["approval_decision", "node_transition", "simulation_execution", "task_update", "terminal_audit"]),
            ),
        )
        .order_by(ExecutionEvent.timestamp.asc())
        .all()
    )

    stage_map = {
        "approval_decision": "approval_reference",
        "node_transition": "task_creation",
        "simulation_execution": "simulation_execution",
        "task_update": "task_progress",
        "terminal_audit": "outcome_handoff",
    }

    timeline = [
        TimelineEntry(
            stage=stage_map.get(e.event_type, e.event_type),
            event_id=e.event_id,
            event_type=e.event_type,
            actor=e.actor,
            state_before=e.state_before,
            state_after=e.state_after,
            tool_input_summary=e.tool_input_summary,
            tool_result_summary=e.tool_result_summary,
            failure_reason=e.failure_reason,
            is_simulated=True,
            timestamp=e.timestamp,
        )
        for e in events
    ]

    handoff = build_monitoring_handoff(
        task,
        approval_id=approval.approval_id if approval else None,
    )

    return TaskTimelineResponse(
        task_id=task.task_id,
        agent_run_id=task.agent_run_id,
        finding_id=task.finding_id,
        approval_id=approval.approval_id if approval else None,
        current_status=task.status,
        is_simulated=True,
        simulation_profile=task.simulation_profile or "default",
        monitoring_handoff=handoff,
        timeline=timeline,
        events=[
            ExecutionEventSchema(
                event_id=e.event_id,
                finding_id=e.finding_id,
                agent_run_id=e.agent_run_id,
                task_id=e.task_id,
                approval_id=e.approval_id,
                actor=e.actor,
                event_type=e.event_type,
                state_before=e.state_before,
                state_after=e.state_after,
                tool_input_summary=e.tool_input_summary,
                tool_result_summary=e.tool_result_summary,
                failure_reason=e.failure_reason,
                timestamp=e.timestamp,
            )
            for e in events
        ],
    )
