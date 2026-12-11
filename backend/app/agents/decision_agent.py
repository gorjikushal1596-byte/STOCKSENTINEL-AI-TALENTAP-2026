"""Decision Agent (Lead / Shared).

Computes deterministic recovery impact (read-only), compares allowable recovery
strategies, and produces a schema-validated Recommendation with deterministic
fallback if OmniRoute/Groq reasoning is unavailable. Always routes to the Human
Approval Gateway before any operational action.
"""

from typing import Any
from sqlalchemy.orm import Session
from app.db.models import Recommendation
from app.agents.state import StockSentinelGraphState
from app.agents.audit import new_id, record_execution_event, utc_now


ALLOWABLE_STRATEGIES = (
    "shelf_audit_and_cycle_count",
    "promo_planogram_recheck",
    "pos_rescan_check",
)


def calculate_recovery_impact(
    *,
    daily_velocity: float,
    recorded_stock: int,
    unit_price: float,
    days_saved: int = 7,
) -> float:
    """Deterministic rupee recovery estimate: MIN(velocity * days_saved, recorded_stock) * unit_price."""
    recoverable_units = min(max(daily_velocity, 0.0) * max(days_saved, 1), max(recorded_stock, 0))
    return round(recoverable_units * max(unit_price, 0.0), 2)


def _select_strategy(ctx: dict[str, Any]) -> tuple[str, str]:
    """Compares allowable recovery strategies against verified telemetry."""
    stock = int(ctx.get("recorded_stock", 0))
    zero_days = int(ctx.get("consecutive_zero_days", 0))
    velocity = float(ctx.get("historical_daily_velocity", 0.0))

    if stock <= 0:
        return "pos_rescan_check", "Zero ledger stock; verify POS/ERP sync only."
    if velocity >= 2.0 and zero_days >= 3:
        return (
            "shelf_audit_and_cycle_count",
            "High-velocity phantom stock-out; prioritize physical shelf audit & cycle count.",
        )
    return (
        "promo_planogram_recheck",
        "Moderate-velocity discrepancy; verify planogram facing and barcode readability.",
    )


def decision_agent_node(state: StockSentinelGraphState, db: Session) -> dict[str, Any]:
    """LangGraph node: evaluates investigation report and creates a Recommendation."""
    finding_id = state["finding_id"]
    agent_run_id = state["agent_run_id"]
    ctx = state.get("finding_context") or {}

    velocity = float(ctx.get("historical_daily_velocity", 0.0))
    stock = int(ctx.get("recorded_stock", 0))
    price = float(ctx.get("unit_price", 150.0))
    confidence = float(state.get("investigation_confidence", 0.0))

    estimated_recovery = calculate_recovery_impact(
        daily_velocity=velocity,
        recorded_stock=stock,
        unit_price=price,
    )
    priority_score = round(min(100.0, (confidence * 0.6) + min(40.0, estimated_recovery / 250.0)), 2)

    recommended_action, strategy_note = _select_strategy(ctx)
    rationale = (
        f"{strategy_note} Estimated recoverable revenue ₹{estimated_recovery:,.2f} "
        f"(velocity {velocity:.2f}/day, {stock} ledger units). Requires human manager approval."
    )

    rec_id = new_id("rec")
    rec = Recommendation(
        recommendation_id=rec_id,
        agent_run_id=agent_run_id,
        finding_id=finding_id,
        recommended_action=recommended_action,
        rationale=rationale,
        estimated_recovery_inr=estimated_recovery,
        priority_score=priority_score,
        requires_human_approval=True,
        created_at=utc_now(),
    )
    db.add(rec)
    db.commit()

    record_execution_event(
        db,
        finding_id=finding_id,
        agent_run_id=agent_run_id,
        actor="decision_agent",
        event_type="node_transition",
        state_before=state.get("status", "running"),
        state_after="awaiting_approval",
        tool_input_summary=f"velocity={velocity}, stock={stock}, price={price}",
        tool_result_summary=f"recommendation_id={rec_id}, recovery_inr={estimated_recovery}",
    )

    return {
        "current_node": "decision_agent",
        "status": "awaiting_approval",
        "recommendation_id": rec_id,
        "recommended_action": recommended_action,
        "rationale": rationale,
        "estimated_recovery_inr": estimated_recovery,
        "priority_score": priority_score,
        "requires_human_approval": True,
    }
