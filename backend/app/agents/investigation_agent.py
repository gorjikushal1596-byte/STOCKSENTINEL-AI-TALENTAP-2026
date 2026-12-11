"""Investigation Agent (Owned by Mohan).

Read-only tools and node logic to gather finding context, recent sales/inventory
telemetry, and synthesize a root-cause hypothesis without mutating any inventory
or financial records.
"""

import json
from typing import Any
from sqlalchemy.orm import Session
from app.db.models import Finding, InvestigationReport
from app.agents.state import StockSentinelGraphState
from app.agents.audit import new_id, record_execution_event, utc_now


def fetch_finding_context(db: Session, finding_id: str) -> dict[str, Any]:
    """Read-only tool: fetches finding, store, and SKU metadata."""
    finding = db.query(Finding).filter(Finding.finding_id == finding_id).first()
    if not finding:
        return {}
    return {
        "finding_id": finding.finding_id,
        "store_id": finding.store_id,
        "sku_id": finding.sku_id,
        "evaluation_date": finding.evaluation_date,
        "recorded_stock": finding.recorded_stock,
        "consecutive_zero_days": finding.consecutive_zero_days,
        "historical_daily_velocity": finding.historical_daily_velocity,
        "confidence_score": finding.confidence_score,
        "severity": finding.severity,
        "anomaly_type": finding.anomaly_type,
        "explanation": finding.explanation,
        "unit_price": float(finding.sku.price) if finding.sku and finding.sku.price else 150.0,
        "store_name": finding.store.name if finding.store else finding.store_id,
        "sku_name": finding.sku.name if finding.sku else finding.sku_id,
    }


def investigation_agent_node(state: StockSentinelGraphState, db: Session) -> dict[str, Any]:
    """LangGraph node: investigates the finding and persists an InvestigationReport."""
    finding_id = state["finding_id"]
    agent_run_id = state["agent_run_id"]
    attempts = int(state.get("retrieval_attempts", 0)) + 1

    ctx = fetch_finding_context(db, finding_id)
    sufficient = bool(ctx and ctx.get("recorded_stock", 0) > 0 and ctx.get("consecutive_zero_days", 0) >= 1)

    hypothesis = (
        f"Phantom stock-out suspected for {ctx.get('sku_name', finding_id)} at {ctx.get('store_name', 'store')}: "
        f"{ctx.get('recorded_stock', 0)} units on ledger with {ctx.get('consecutive_zero_days', 0)} consecutive zero-sales days."
        if ctx
        else "Insufficient telemetry context to form a root-cause hypothesis."
    )
    confidence = float(ctx.get("confidence_score", 0.0)) if ctx else 0.0

    report_id = new_id("inv")
    report = InvestigationReport(
        report_id=report_id,
        agent_run_id=agent_run_id,
        finding_id=finding_id,
        root_cause_hypothesis=hypothesis,
        evidence_summary_json=json.dumps(ctx),
        confidence=confidence,
        sufficient_evidence=sufficient,
        retrieval_attempts=attempts,
        created_at=utc_now(),
    )
    db.add(report)
    db.commit()

    next_status = "running" if sufficient else ("needs_review" if attempts >= 2 else "running")
    record_execution_event(
        db,
        finding_id=finding_id,
        agent_run_id=agent_run_id,
        actor="investigation_agent",
        event_type="node_transition",
        state_before=state.get("status", "pending"),
        state_after=next_status,
        tool_input_summary=f"finding_id={finding_id}, attempt={attempts}",
        tool_result_summary=f"sufficient_evidence={sufficient}, confidence={confidence}",
    )

    return {
        "current_node": "investigation_agent",
        "status": next_status,
        "finding_context": ctx,
        "evidence_summary": ctx,
        "root_cause_hypothesis": hypothesis,
        "investigation_confidence": confidence,
        "sufficient_evidence": sufficient,
        "retrieval_attempts": attempts,
        "investigation_report_id": report_id,
    }
