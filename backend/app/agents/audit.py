"""Shared audit logging and safety boundary helpers for StockSentinel AI 2.0.

Safety Boundaries:
- No agent or tool may directly alter `DailyRecord.on_hand_stock`, `DailyRecord.sales`,
  delete inventory records, modify financial figures, or trigger unapproved external actions.
"""

import uuid
from datetime import datetime, timezone
from sqlalchemy.orm import Session
from app.db.models import ExecutionEvent


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def record_execution_event(
    db: Session,
    *,
    finding_id: str,
    agent_run_id: str,
    actor: str,
    event_type: str,
    state_before: str | None = None,
    state_after: str | None = None,
    task_id: str | None = None,
    approval_id: str | None = None,
    tool_input_summary: str | None = None,
    tool_result_summary: str | None = None,
    failure_reason: str | None = None,
) -> ExecutionEvent:
    """Persists an immutable audit event for every node transition, tool call, or gateway decision."""
    event = ExecutionEvent(
        event_id=new_id("evt"),
        finding_id=finding_id,
        agent_run_id=agent_run_id,
        task_id=task_id,
        approval_id=approval_id,
        actor=actor,
        event_type=event_type,
        state_before=state_before,
        state_after=state_after,
        tool_input_summary=tool_input_summary,
        tool_result_summary=tool_result_summary,
        failure_reason=failure_reason,
        timestamp=utc_now(),
    )
    db.add(event)
    db.commit()
    db.refresh(event)
    return event
