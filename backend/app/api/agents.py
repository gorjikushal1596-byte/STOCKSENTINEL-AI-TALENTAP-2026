"""FastAPI routes for StockSentinel AI 2.0 LangGraph Multi-Agent Orchestration."""

import json
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.db.models import (
    AgentRun,
    Approval,
    ExecutionEvent,
    Finding,
    InvestigationReport,
    OperationalTask,
    Recommendation,
    ResolutionFeedback,
)
from app.schemas.agent import (
    AgentRunCreateRequest,
    AgentRunResponse,
    ApprovalRequest,
    ApprovalSchema,
    ExecutionEventSchema,
    InvestigationReportSchema,
    OperationalTaskSchema,
    RecommendationSchema,
    ResolutionFeedbackSchema,
    TaskUpdateRequest,
)
from app.agents.audit import new_id, record_execution_event, utc_now
from app.agents.graph import build_stocksentinel_graph
from app.agents.human_gateway import approve_action
from app.agents.operations_agent import update_task_status
from app.agents.monitoring_agent import record_agent_feedback

router = APIRouter(prefix="/api", tags=["agents-2.0"])


def _build_run_response(db: Session, run: AgentRun) -> AgentRunResponse:
    inv = db.query(InvestigationReport).filter(InvestigationReport.agent_run_id == run.agent_run_id).first()
    rec = db.query(Recommendation).filter(Recommendation.agent_run_id == run.agent_run_id).first()
    apr = db.query(Approval).filter(Approval.agent_run_id == run.agent_run_id).first()
    tasks = db.query(OperationalTask).filter(OperationalTask.agent_run_id == run.agent_run_id).all()
    events = (
        db.query(ExecutionEvent)
        .filter(ExecutionEvent.agent_run_id == run.agent_run_id)
        .order_by(ExecutionEvent.timestamp.asc())
        .all()
    )
    feedback = db.query(ResolutionFeedback).filter(ResolutionFeedback.agent_run_id == run.agent_run_id).all()

    return AgentRunResponse(
        agent_run_id=run.agent_run_id,
        finding_id=run.finding_id,
        status=run.status,
        current_node=run.current_node,
        actor=run.actor,
        failure_reason=run.failure_reason,
        created_at=run.created_at,
        updated_at=run.updated_at,
        investigation_report=InvestigationReportSchema(
            report_id=inv.report_id,
            agent_run_id=inv.agent_run_id,
            finding_id=inv.finding_id,
            root_cause_hypothesis=inv.root_cause_hypothesis,
            evidence_summary=json.loads(inv.evidence_summary_json or "{}"),
            confidence=inv.confidence,
            sufficient_evidence=inv.sufficient_evidence,
            retrieval_attempts=inv.retrieval_attempts,
            created_at=inv.created_at,
        ) if inv else None,
        recommendation=RecommendationSchema(
            recommendation_id=rec.recommendation_id,
            agent_run_id=rec.agent_run_id,
            finding_id=rec.finding_id,
            recommended_action=rec.recommended_action,
            rationale=rec.rationale,
            estimated_recovery_inr=rec.estimated_recovery_inr,
            priority_score=rec.priority_score,
            requires_human_approval=rec.requires_human_approval,
            created_at=rec.created_at,
        ) if rec else None,
        approval=ApprovalSchema(
            approval_id=apr.approval_id,
            agent_run_id=apr.agent_run_id,
            finding_id=apr.finding_id,
            decision=apr.decision,
            actor=apr.actor,
            actor_role=apr.actor_role,
            notes=apr.notes,
            manager_notes=apr.manager_notes,
            override_parameters=json.loads(apr.override_parameters_json) if apr.override_parameters_json else {},
            decided_at=apr.decided_at,
            created_at=apr.created_at,
        ) if apr else None,
        tasks=[
            OperationalTaskSchema(
                task_id=t.task_id,
                agent_run_id=t.agent_run_id,
                finding_id=t.finding_id,
                action_type=t.action_type,
                assigned_role=t.assigned_role,
                status=t.status,  # type: ignore
                instructions=t.instructions,
                location=t.location,
                is_simulated=bool(t.is_simulated if t.is_simulated is not None else True),
                simulation_profile=t.simulation_profile or "default",
                outcome_notes=t.outcome_notes,
                failure_reason=t.failure_reason,
                simulation_summary=t.simulation_summary,
                created_at=t.created_at,
                updated_at=t.updated_at,
            )
            for t in tasks
        ],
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
        feedback=[
            ResolutionFeedbackSchema(
                feedback_id=f.feedback_id,
                agent_run_id=f.agent_run_id,
                finding_id=f.finding_id,
                task_id=f.task_id,
                outcome=f.outcome,
                recovered_units=f.recovered_units,
                recovered_revenue_inr=f.recovered_revenue_inr,
                actor=f.actor,
                notes=f.notes,
                created_at=f.created_at,
            )
            for f in feedback
        ],
    )


@router.post("/findings/{finding_id}/agent-runs", response_model=AgentRunResponse)
def start_agent_run(
    finding_id: str,
    payload: AgentRunCreateRequest | None = None,
    db: Session = Depends(get_db),
):
    """Starts a LangGraph multi-agent run for a finding, pausing at the Human Approval Gateway."""
    finding = db.query(Finding).filter(Finding.finding_id == finding_id).first()
    if not finding:
        raise HTTPException(status_code=404, detail=f"Finding '{finding_id}' not found.")

    req = payload or AgentRunCreateRequest()
    run_id = new_id("run")
    run = AgentRun(
        agent_run_id=run_id,
        finding_id=finding_id,
        status="running",
        current_node="investigation_agent",
        actor=req.actor,
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    db.add(run)
    db.commit()

    record_execution_event(
        db,
        finding_id=finding_id,
        agent_run_id=run_id,
        actor=req.actor,
        event_type="run_started",
        state_before="pending",
        state_after="running",
        tool_input_summary=f"actor_role={req.actor_role}",
    )

    graph = build_stocksentinel_graph(db)
    config = {"configurable": {"thread_id": run_id}}
    initial_state = {
        "agent_run_id": run_id,
        "finding_id": finding_id,
        "actor": req.actor,
        "actor_role": req.actor_role,
        "status": "running",
        "retrieval_attempts": 0,
        "approval_decision": "pending",
        "simulation_profile": req.simulation_profile,
        "is_simulated": True,
    }
    result_state = graph.invoke(initial_state, config=config)

    run.status = result_state.get("status", "awaiting_approval")
    run.current_node = result_state.get("current_node", "decision_agent")
    run.state_json = json.dumps({k: v for k, v in result_state.items() if k != "finding_context"}, default=str)
    run.updated_at = utc_now()
    db.commit()
    db.refresh(run)

    return _build_run_response(db, run)


@router.get("/findings/{finding_id}/agent-runs", response_model=list[AgentRunResponse])
def list_finding_agent_runs(finding_id: str, db: Session = Depends(get_db)):
    """Lists all AgentRuns for a given finding, newest first."""
    runs = (
        db.query(AgentRun)
        .filter(AgentRun.finding_id == finding_id)
        .order_by(AgentRun.created_at.desc())
        .all()
    )
    return [_build_run_response(db, r) for r in runs]


@router.get("/agent-runs/{agent_run_id}", response_model=AgentRunResponse)
def get_agent_run(agent_run_id: str, db: Session = Depends(get_db)):
    """Retrieves the current state, artifacts, tasks, and audit events of an AgentRun."""
    run = db.query(AgentRun).filter(AgentRun.agent_run_id == agent_run_id).first()
    if not run:
        raise HTTPException(status_code=404, detail=f"AgentRun '{agent_run_id}' not found.")
    return _build_run_response(db, run)


@router.post("/agent-runs/{agent_run_id}/approval", response_model=AgentRunResponse)
def submit_approval(
    agent_run_id: str,
    payload: ApprovalRequest,
    db: Session = Depends(get_db),
):
    """Human Approval Gateway: approves or rejects a paused AgentRun and resumes LangGraph."""
    overrides = dict(payload.override_parameters or {})
    if payload.decision.lower() == "modified" and payload.modified_action and "action_type" not in overrides:
        overrides["action_type"] = payload.modified_action

    try:
        approval = approve_action(
            db,
            agent_run_id=agent_run_id,
            decision=payload.decision,
            actor=payload.actor,
            actor_role=payload.actor_role,
            notes=payload.notes,
            manager_notes=payload.manager_notes,
            override_parameters=overrides or None,
        )
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    run = db.query(AgentRun).filter(AgentRun.agent_run_id == agent_run_id).first()
    graph = build_stocksentinel_graph(db)
    config = {"configurable": {"thread_id": agent_run_id}}
    state_updates = {
        "approval_id": approval.approval_id,
        "approval_decision": approval.decision,
        "approval_actor": payload.actor,
        "approval_notes": payload.notes,
        "manager_notes": payload.manager_notes,
        "override_parameters": payload.override_parameters or {},
        "status": approval.decision,
    }
    if approval.decision.lower() == "modified" and payload.modified_action:
        state_updates["recommended_action"] = payload.modified_action

    graph.update_state(config, state_updates)
    resumed_state = graph.invoke(None, config=config)

    if run:
        run.status = resumed_state.get("status", run.status)
        run.current_node = resumed_state.get("current_node", "monitoring_agent")
        run.updated_at = utc_now()
        db.commit()
        db.refresh(run)

    return _build_run_response(db, run)  # type: ignore


@router.post("/agent-runs/{agent_run_id}/task-update", response_model=OperationalTaskSchema)
def update_agent_run_task(
    agent_run_id: str,
    payload: TaskUpdateRequest,
    db: Session = Depends(get_db),
):
    """Updates the latest OperationalTask for an AgentRun and triggers monitoring feedback."""
    task = (
        db.query(OperationalTask)
        .filter(OperationalTask.agent_run_id == agent_run_id)
        .order_by(OperationalTask.created_at.desc())
        .first()
    )
    if not task:
        raise HTTPException(status_code=404, detail=f"No OperationalTask found for AgentRun '{agent_run_id}'.")
    return update_operational_task(task.task_id, payload, db)


@router.post("/tasks/{task_id}/status", response_model=OperationalTaskSchema)
def update_operational_task(
    task_id: str,
    payload: TaskUpdateRequest,
    db: Session = Depends(get_db),
):
    """Updates an OperationalTask status and optionally records resolution feedback."""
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

    if task.status == "completed" and payload.recovered_units is not None:
        record_agent_feedback(
            db,
            agent_run_id=task.agent_run_id,
            finding_id=task.finding_id,
            task_id=task.task_id,
            outcome="stock_restored",
            actor=payload.actor,
            recovered_units=payload.recovered_units,
            notes=payload.notes or task.outcome_notes,
        )
    elif payload.status in ("failed", "cancelled"):
        record_agent_feedback(
            db,
            agent_run_id=task.agent_run_id,
            finding_id=task.finding_id,
            task_id=task.task_id,
            outcome="unresolved",
            actor=payload.actor,
            recovered_units=0,
            notes=payload.notes or f"Task marked {payload.status}",
        )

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
