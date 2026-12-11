"""Investigation Agent (Owned by Mohan).

LangGraph node and deterministic/LLM reasoning logic that invokes strictly
read-only backend tools to gather finding, inventory, sales, and store evidence,
produces a Pydantic-validated InvestigationReport, enforces bounded retries on
insufficient evidence, and falls back safely on LLM or schema failures without
ever mutating operational inventory or financial data.
"""

import json
import logging
import os
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy.orm import Session

from app.agents.audit import new_id, record_execution_event, utc_now
from app.agents.investigation_tools import (
    FindingDetailsResult,
    InventoryHistoryResult,
    SalesEvidenceResult,
    StoreInformationResult,
    get_finding_details,
    get_inventory_history,
    get_sales_evidence,
    get_store_information,
)
from app.agents.state import StockSentinelGraphState
from app.db.models import InvestigationReport

logger = logging.getLogger("stocksentinel.investigation_agent")

MAX_RETRIEVAL_ATTEMPTS = 2
_PLACEHOLDER_KEYS = {"", "your_omniroute_api_key_here", "changeme", "none", "null"}


class LLMInvestigationOutput(BaseModel):
    """Strict Pydantic schema enforced on LLM investigation responses."""

    primary_hypothesis: str = Field(..., min_length=10, max_length=1000)
    root_cause_hypotheses: list[str] = Field(..., min_length=1, max_length=5)
    evidence_sufficient: bool
    confidence: float = Field(..., ge=0.0, le=100.0)

    @field_validator("primary_hypothesis")
    @classmethod
    def _validate_primary_hypothesis(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("primary_hypothesis must not be empty.")
        return _frame_as_hypothesis(cleaned)

    @field_validator("root_cause_hypotheses")
    @classmethod
    def _validate_hypotheses_list(cls, values: list[str]) -> list[str]:
        cleaned = [_frame_as_hypothesis(v.strip()) for v in values if isinstance(v, str) and v.strip()]
        if not cleaned:
            raise ValueError("root_cause_hypotheses must contain at least one non-empty hypothesis.")
        return cleaned


class ValidatedInvestigationReport(BaseModel):
    """Pydantic-validated InvestigationReport payload produced by the Investigation Agent."""

    finding_id: str
    evidence_bundle: dict[str, Any] = Field(default_factory=dict)
    root_cause_hypotheses: list[str] = Field(..., min_length=1)
    primary_hypothesis: str = Field(..., min_length=1)
    evidence_sufficient: bool
    confidence: float = Field(..., ge=0.0, le=100.0)
    retrieval_attempts: int = Field(..., ge=1)
    status_outcome: Literal["proceed", "retry_retrieval", "needs_review"]
    reasoning_source: Literal["llm_validated", "deterministic_fallback"]
    failure_reason: str | None = None


def _frame_as_hypothesis(text: str) -> str:
    """Ensures model-generated statements remain framed as hypotheses, not verified shelf truth."""
    lowered = text.lower()
    markers = ("hypothesis", "suspected", "may ", "might ", "could ", "possible ", "potential ", "likely", "needs review")
    if any(marker in lowered for marker in markers):
        return text
    return f"Hypothesis (unverified): {text}"


def fetch_finding_context(db: Session, finding_id: str) -> dict[str, Any]:
    """Backward-compatible read-only helper wrapping `get_finding_details`."""
    details = get_finding_details(db, finding_id)
    if not details.found:
        return {}
    return _build_finding_context_dict(details)


def _build_finding_context_dict(details: FindingDetailsResult) -> dict[str, Any]:
    """Builds the flat finding context dictionary expected by downstream Decision Agent."""
    if not details.found:
        return {}
    return {
        "finding_id": details.finding_id,
        "store_id": details.store_id,
        "sku_id": details.sku_id,
        "evaluation_date": details.evaluation_date,
        "recorded_stock": details.recorded_stock or 0,
        "consecutive_zero_days": details.consecutive_zero_days or 0,
        "historical_daily_velocity": details.historical_daily_velocity or 0.0,
        "confidence_score": details.confidence_score or 0.0,
        "severity": details.severity or "ROUTINE",
        "anomaly_type": details.anomaly_type or "unclassified",
        "explanation": details.explanation or "",
        "unit_price": float(details.unit_price) if details.unit_price is not None else 150.0,
        "store_name": details.store_name or details.store_id,
        "sku_name": details.sku_name or details.sku_id,
        "shelf_bay": details.shelf_bay,
        "sku_category": details.sku_category,
    }


def _evaluate_evidence_sufficiency(
    finding: FindingDetailsResult,
    inventory: InventoryHistoryResult | None,
    sales: SalesEvidenceResult | None,
    store: StoreInformationResult | None,
) -> tuple[bool, list[str]]:
    """Determines whether verified tool outputs are sufficient to proceed to Decision Agent."""
    reasons: list[str] = []

    if not finding.found:
        reasons.extend(finding.missing_data_indicators or ["Finding record missing."])
        return False, reasons

    if (finding.recorded_stock or 0) <= 0:
        reasons.append("Recorded stock is <= 0; no positive-ledger phantom stock-out contradiction.")
    if (finding.consecutive_zero_days or 0) < 1:
        reasons.append("Consecutive zero-sales days < 1; insufficient zero-sales streak.")
    if not store or not store.found:
        reasons.append("Store master metadata is missing.")
    if not inventory or not inventory.found or inventory.record_count < 1:
        reasons.append("Verified inventory history records are missing.")
    if not sales or not sales.found or sales.record_count < 1:
        reasons.append("Verified sales evidence records are missing.")

    for res in (finding, inventory, sales, store):
        if res is not None:
            for indicator in res.missing_data_indicators:
                if indicator not in reasons:
                    reasons.append(indicator)

    sufficient = (
        finding.found
        and (finding.recorded_stock or 0) > 0
        and (finding.consecutive_zero_days or 0) >= 1
        and bool(store and store.found)
        and bool(inventory and inventory.found and inventory.record_count >= 1)
        and bool(sales and sales.found and sales.record_count >= 1)
    )
    return sufficient, reasons


def _build_evidence_bundle(
    *,
    finding: FindingDetailsResult,
    inventory: InventoryHistoryResult | None,
    sales: SalesEvidenceResult | None,
    store: StoreInformationResult | None,
    missing_indicators: list[str],
    retrieval_mode: str,
) -> dict[str, Any]:
    """Constructs a strictly grounded evidence bundle from verified tool outputs."""
    return {
        "retrieval_mode": retrieval_mode,
        "finding": {
            "found": finding.found,
            "finding_id": finding.finding_id,
            "store_id": finding.store_id,
            "sku_id": finding.sku_id,
            "sku_name": finding.sku_name,
            "sku_category": finding.sku_category,
            "shelf_bay": finding.shelf_bay,
            "unit_price": finding.unit_price,
            "evaluation_date": finding.evaluation_date,
            "recorded_stock": finding.recorded_stock,
            "consecutive_zero_days": finding.consecutive_zero_days,
            "historical_daily_velocity": finding.historical_daily_velocity,
            "confidence_score": finding.confidence_score,
            "severity": finding.severity,
            "anomaly_type": finding.anomaly_type,
        },
        "inventory_history": (
            {
                "found": inventory.found,
                "record_count": inventory.record_count,
                "latest_date": inventory.latest_date,
                "latest_on_hand_stock": inventory.latest_on_hand_stock,
                "min_stock": inventory.min_stock,
                "max_stock": inventory.max_stock,
                "positive_stock_days": inventory.positive_stock_days,
                "zero_stock_days": inventory.zero_stock_days,
                "recent_points": [p.model_dump() for p in inventory.history[-7:]],
            }
            if inventory
            else {"found": False, "record_count": 0}
        ),
        "sales_evidence": (
            {
                "found": sales.found,
                "record_count": sales.record_count,
                "total_sales": sales.total_sales,
                "avg_daily_sales": sales.avg_daily_sales,
                "baseline_in_stock_velocity": sales.baseline_in_stock_velocity,
                "consecutive_zero_sales_days": sales.consecutive_zero_sales_days,
                "holiday_zero_days": sales.holiday_zero_days,
                "promo_during_zero_days": sales.promo_during_zero_days,
                "last_sale_date": sales.last_sale_date,
                "last_sale_units": sales.last_sale_units,
            }
            if sales
            else {"found": False, "record_count": 0}
        ),
        "store_information": (
            {
                "found": store.found,
                "store_id": store.store_id,
                "store_name": store.store_name,
                "city_tier": store.city_tier,
                "format": store.format,
                "size_sqft": store.size_sqft,
                "active_sku_count": store.active_sku_count,
                "promotion_days_in_window": store.promotion_days_in_window,
                "holiday_days_in_window": store.holiday_days_in_window,
                "is_promotion_on_eval_date": store.is_promotion_on_eval_date,
                "is_holiday_on_eval_date": store.is_holiday_on_eval_date,
            }
            if store
            else {"found": False}
        ),
        "missing_data_indicators": missing_indicators,
    }


def _strip_json_fences(raw_text: str) -> str:
    """Extracts a JSON object string from an LLM reply that may include markdown fences."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```json"):
        cleaned = cleaned[7:]
    elif cleaned.startswith("```"):
        cleaned = cleaned[3:]
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3]
    cleaned = cleaned.strip()
    start_idx = cleaned.find("{")
    end_idx = cleaned.rfind("}")
    if start_idx != -1 and end_idx != -1 and end_idx >= start_idx:
        return cleaned[start_idx : end_idx + 1]
    return cleaned


def _call_investigation_llm(evidence_bundle: dict[str, Any]) -> tuple[LLMInvestigationOutput | None, str | None]:
    """Queries OmniRoute / Groq LLM and strictly validates response against LLMInvestigationOutput.

    Returns `(validated_output, failure_reason)`. Never raises on service or schema errors.
    """
    enabled = os.getenv("OMNIROUTE_ENABLED", "true").lower() in ("true", "1", "yes")
    api_key = os.getenv("OMNIROUTE_API_KEY", "").strip()
    if not enabled:
        return None, "llm_disabled: OMNIROUTE_ENABLED is false"
    if api_key.lower() in _PLACEHOLDER_KEYS:
        return None, "llm_unconfigured: OMNIROUTE_API_KEY missing"

    api_base = os.getenv("OMNIROUTE_API_BASE", "http://127.0.0.1:20128/v1").rstrip("/")
    model = os.getenv("OMNIROUTE_MODEL", "groq/openai/gpt-oss-120b")
    timeout_s = float(os.getenv("INVESTIGATION_LLM_TIMEOUT_S", "6.0"))

    prompt = (
        "You are StockSentinel AI's Investigation Agent. Analyze ONLY the verified JSON evidence below. "
        "Frame all conclusions strictly as unverified hypotheses (never state shelf reality as confirmed fact). "
        "Do not invent numbers or metrics absent from the evidence.\n\n"
        f"VERIFIED_EVIDENCE:\n{json.dumps(evidence_bundle, default=str)}\n\n"
        "Return strict raw JSON (no markdown) matching:\n"
        "{\n"
        '  "primary_hypothesis": "1-2 sentence hypothesis framed as unverified",\n'
        '  "root_cause_hypotheses": ["Hypothesis 1", "Hypothesis 2"],\n'
        '  "evidence_sufficient": true or false,\n'
        '  "confidence": float between 0 and 100\n'
        "}"
    )

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": "You are a retail inventory investigation analyst. Reply ONLY with valid JSON.",
            },
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.1,
        "max_tokens": 500,
    }

    try:
        with httpx.Client(timeout=timeout_s) as client:
            response = client.post(f"{api_base}/chat/completions", headers=headers, json=payload)
    except httpx.TimeoutException as exc:
        logger.warning("Investigation LLM timed out: %s", exc)
        return None, f"llm_timeout: {exc}"
    except Exception as exc:
        logger.warning("Investigation LLM request failed: %s", exc)
        return None, f"llm_service_error: {exc}"

    if response.status_code != 200:
        logger.warning("Investigation LLM returned HTTP %s", response.status_code)
        return None, f"llm_http_error: status={response.status_code}"

    try:
        resp_json = response.json()
        choices = resp_json.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ValueError("Missing 'choices' list in LLM response.")
        content = choices[0].get("message", {}).get("content", "")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Empty content in LLM response.")
        parsed = json.loads(_strip_json_fences(content))
        validated = LLMInvestigationOutput.model_validate(parsed)
        return validated, None
    except (json.JSONDecodeError, ValidationError, ValueError, TypeError, KeyError, AttributeError) as exc:
        logger.warning("Invalid LLM investigation schema/payload: %s", exc)
        return None, f"invalid_llm_schema: {exc}"


def _build_deterministic_hypotheses(
    finding: FindingDetailsResult,
    inventory: InventoryHistoryResult | None,
    sales: SalesEvidenceResult | None,
    store: StoreInformationResult | None,
    sufficient: bool,
    attempts: int,
    missing_indicators: list[str],
) -> tuple[str, list[str], float]:
    """Generates grounded deterministic hypotheses and confidence without inventing facts."""
    if not sufficient:
        gap_note = "; ".join(missing_indicators[:3]) if missing_indicators else "incomplete verified telemetry"
        if attempts >= MAX_RETRIEVAL_ATTEMPTS:
            primary = (
                f"Needs review: insufficient verified telemetry for finding '{finding.finding_id}' "
                f"after {attempts} retrieval attempt(s) ({gap_note})."
            )
        else:
            primary = (
                f"Hypothesis pending additional retrieval: verified evidence is incomplete for finding "
                f"'{finding.finding_id}' ({gap_note})."
            )
        hypotheses = [
            primary,
            "Hypothesis: missing or sparse daily telemetry prevents ruling out normal low-velocity variance or data lag.",
        ]
        confidence = round(min(float(finding.confidence_score or 0.0), 35.0), 2) if finding.found else 0.0
        return primary, hypotheses, confidence

    sku_label = finding.sku_name or finding.sku_id or finding.finding_id
    store_label = finding.store_name or finding.store_id or "store"
    bay_label = finding.shelf_bay or "assigned shelf bay"
    zero_days = sales.consecutive_zero_sales_days if sales and sales.consecutive_zero_sales_days else (finding.consecutive_zero_days or 0)
    stock = finding.recorded_stock or 0
    velocity = sales.baseline_in_stock_velocity if (sales and sales.baseline_in_stock_velocity > 0) else (finding.historical_daily_velocity or 0.0)

    primary = (
        f"Hypothesis: potential phantom stock-out for {sku_label} at {store_label} ({bay_label}); "
        f"ledger shows {stock} unit(s) alongside {zero_days} consecutive zero-sales day(s) "
        f"(baseline velocity ~{velocity:.2f}/day)."
    )
    hypotheses = [
        primary,
        f"Hypothesis: physical units may be misplaced off {bay_label} (e.g., top-stock riser, backroom, or return bin) despite positive ERP stock.",
        "Hypothesis: unrecorded shrinkage, damaged inventory, or shelf-tag/barcode scan obstruction may explain zero POS sales.",
    ]
    if store and store.is_promotion_on_eval_date:
        hypotheses.append(
            "Hypothesis: active promotion flag on evaluation date increases suspicion of physical shelf depletion rather than demand lull."
        )
    if inventory and inventory.min_stock is not None and inventory.max_stock is not None and inventory.min_stock == inventory.max_stock:
        hypotheses.append(
            f"Hypothesis: flat ledger stock at {inventory.latest_on_hand_stock} units across {inventory.record_count} recorded days suggests stalled replenishment/POS decrement."
        )

    confidence = float(finding.confidence_score if finding.confidence_score is not None else 75.0)
    confidence = round(max(0.0, min(100.0, confidence)), 2)
    return primary, hypotheses, confidence


def _build_validated_report(
    *,
    finding: FindingDetailsResult,
    inventory: InventoryHistoryResult | None,
    sales: SalesEvidenceResult | None,
    store: StoreInformationResult | None,
    sufficient: bool,
    missing_indicators: list[str],
    attempts: int,
    retrieval_mode: str,
) -> ValidatedInvestigationReport:
    """Synthesizes evidence via LLM (with Pydantic validation) or deterministic fallback."""
    evidence_bundle = _build_evidence_bundle(
        finding=finding,
        inventory=inventory,
        sales=sales,
        store=store,
        missing_indicators=missing_indicators,
        retrieval_mode=retrieval_mode,
    )

    llm_output, failure_reason = _call_investigation_llm(evidence_bundle)

    if llm_output is not None:
        # LLM cannot override verified backend data insufficiency to force True.
        effective_sufficient = bool(sufficient and llm_output.evidence_sufficient)
        primary_hypothesis = llm_output.primary_hypothesis
        hypotheses = llm_output.root_cause_hypotheses
        confidence = round(float(llm_output.confidence), 2)
        reasoning_source: Literal["llm_validated", "deterministic_fallback"] = "llm_validated"

        if not effective_sufficient and attempts >= MAX_RETRIEVAL_ATTEMPTS:
            primary_hypothesis = (
                f"Needs review: insufficient verified telemetry for finding '{finding.finding_id}' "
                f"after {attempts} retrieval attempt(s)."
            )
    else:
        effective_sufficient = sufficient
        primary_hypothesis, hypotheses, confidence = _build_deterministic_hypotheses(
            finding=finding,
            inventory=inventory,
            sales=sales,
            store=store,
            sufficient=sufficient,
            attempts=attempts,
            missing_indicators=missing_indicators,
        )
        reasoning_source = "deterministic_fallback"

    if effective_sufficient:
        status_outcome: Literal["proceed", "retry_retrieval", "needs_review"] = "proceed"
    elif attempts < MAX_RETRIEVAL_ATTEMPTS:
        status_outcome = "retry_retrieval"
    else:
        status_outcome = "needs_review"

    return ValidatedInvestigationReport(
        finding_id=finding.finding_id,
        evidence_bundle=evidence_bundle,
        root_cause_hypotheses=hypotheses,
        primary_hypothesis=primary_hypothesis,
        evidence_sufficient=effective_sufficient,
        confidence=confidence,
        retrieval_attempts=attempts,
        status_outcome=status_outcome,
        reasoning_source=reasoning_source,
        failure_reason=failure_reason,
    )


def _record_tool_audit(
    db: Session,
    *,
    finding_id: str,
    agent_run_id: str,
    tool_name: str,
    tool_input_summary: str,
    tool_result_summary: str,
    state_status: str,
) -> None:
    """Records a read-only tool invocation in the immutable ExecutionEvent audit table."""
    record_execution_event(
        db,
        finding_id=finding_id,
        agent_run_id=agent_run_id,
        actor="investigation_agent",
        event_type="tool_call",
        state_before=state_status,
        state_after=state_status,
        tool_input_summary=f"{tool_name}({tool_input_summary})",
        tool_result_summary=tool_result_summary,
    )


def investigation_agent_node(state: StockSentinelGraphState, db: Session) -> dict[str, Any]:
    """LangGraph node: runs read-only tools, validates report, and handles bounded fallback."""
    finding_id = state["finding_id"]
    agent_run_id = state["agent_run_id"]
    attempts = int(state.get("retrieval_attempts", 0)) + 1
    state_before = state.get("status", "running")
    is_expanded_retry = attempts >= MAX_RETRIEVAL_ATTEMPTS

    retrieval_mode = "expanded_bounded_retry" if is_expanded_retry else "standard_window"
    history_limit = 90 if is_expanded_retry else 30
    store_lookback = 45 if is_expanded_retry else 14

    # Tool 1: Finding Details
    finding_res = get_finding_details(db, finding_id)
    _record_tool_audit(
        db,
        finding_id=finding_id,
        agent_run_id=agent_run_id,
        tool_name="get_finding_details",
        tool_input_summary=finding_res.tool_input_summary,
        tool_result_summary=finding_res.tool_result_summary,
        state_status=state_before,
    )

    inventory_res: InventoryHistoryResult | None = None
    sales_res: SalesEvidenceResult | None = None
    store_res: StoreInformationResult | None = None
    tool_summaries: dict[str, dict[str, str]] = {
        "get_finding_details": {
            "input": finding_res.tool_input_summary,
            "result": finding_res.tool_result_summary,
        }
    }

    if finding_res.found and finding_res.store_id and finding_res.sku_id:
        end_date = None if is_expanded_retry else finding_res.evaluation_date
        dataset_id = None if is_expanded_retry else finding_res.dataset_id

        # Tool 2: Inventory History
        inventory_res = get_inventory_history(
            db,
            finding_res.store_id,
            finding_res.sku_id,
            end_date=end_date,
            limit_days=history_limit,
            dataset_id=dataset_id,
        )
        _record_tool_audit(
            db,
            finding_id=finding_id,
            agent_run_id=agent_run_id,
            tool_name="get_inventory_history",
            tool_input_summary=inventory_res.tool_input_summary,
            tool_result_summary=inventory_res.tool_result_summary,
            state_status=state_before,
        )
        tool_summaries["get_inventory_history"] = {
            "input": inventory_res.tool_input_summary,
            "result": inventory_res.tool_result_summary,
        }

        # Tool 3: Sales Evidence
        sales_res = get_sales_evidence(
            db,
            finding_res.store_id,
            finding_res.sku_id,
            end_date=end_date,
            limit_days=history_limit,
            dataset_id=dataset_id,
        )
        _record_tool_audit(
            db,
            finding_id=finding_id,
            agent_run_id=agent_run_id,
            tool_name="get_sales_evidence",
            tool_input_summary=sales_res.tool_input_summary,
            tool_result_summary=sales_res.tool_result_summary,
            state_status=state_before,
        )
        tool_summaries["get_sales_evidence"] = {
            "input": sales_res.tool_input_summary,
            "result": sales_res.tool_result_summary,
        }

        # Tool 4: Store Information
        store_res = get_store_information(
            db,
            finding_res.store_id,
            evaluation_date=finding_res.evaluation_date,
            lookback_days=store_lookback,
            dataset_id=dataset_id,
        )
        _record_tool_audit(
            db,
            finding_id=finding_id,
            agent_run_id=agent_run_id,
            tool_name="get_store_information",
            tool_input_summary=store_res.tool_input_summary,
            tool_result_summary=store_res.tool_result_summary,
            state_status=state_before,
        )
        tool_summaries["get_store_information"] = {
            "input": store_res.tool_input_summary,
            "result": store_res.tool_result_summary,
        }

    sufficient, missing_indicators = _evaluate_evidence_sufficiency(
        finding_res,
        inventory_res,
        sales_res,
        store_res,
    )

    validated = _build_validated_report(
        finding=finding_res,
        inventory=inventory_res,
        sales=sales_res,
        store=store_res,
        sufficient=sufficient,
        missing_indicators=missing_indicators,
        attempts=attempts,
        retrieval_mode=retrieval_mode,
    )

    finding_context = _build_finding_context_dict(finding_res)
    evidence_summary_payload: dict[str, Any] = {
        **finding_context,
        "evidence_bundle": validated.evidence_bundle,
        "root_cause_hypotheses": validated.root_cause_hypotheses,
        "evidence_sufficient": validated.evidence_sufficient,
        "status_outcome": validated.status_outcome,
        "reasoning_source": validated.reasoning_source,
        "failure_reason": validated.failure_reason,
        "tool_summaries": tool_summaries,
    }

    existing_report = (
        db.query(InvestigationReport)
        .filter(InvestigationReport.agent_run_id == agent_run_id)
        .first()
    )
    if existing_report:
        report_id = existing_report.report_id
        existing_report.root_cause_hypothesis = validated.primary_hypothesis
        existing_report.evidence_summary_json = json.dumps(evidence_summary_payload, default=str)
        existing_report.confidence = validated.confidence
        existing_report.sufficient_evidence = validated.evidence_sufficient
        existing_report.retrieval_attempts = attempts
        existing_report.created_at = utc_now()
    else:
        report_id = new_id("inv")
        report = InvestigationReport(
            report_id=report_id,
            agent_run_id=agent_run_id,
            finding_id=finding_id,
            root_cause_hypothesis=validated.primary_hypothesis,
            evidence_summary_json=json.dumps(evidence_summary_payload, default=str),
            confidence=validated.confidence,
            sufficient_evidence=validated.evidence_sufficient,
            retrieval_attempts=attempts,
            created_at=utc_now(),
        )
        db.add(report)
    db.commit()

    next_status = "needs_review" if validated.status_outcome == "needs_review" else "running"

    record_execution_event(
        db,
        finding_id=finding_id,
        agent_run_id=agent_run_id,
        actor="investigation_agent",
        event_type="node_transition",
        state_before=state_before,
        state_after=next_status,
        tool_input_summary=f"finding_id={finding_id}, attempt={attempts}, mode={retrieval_mode}",
        tool_result_summary=(
            f"sufficient_evidence={validated.evidence_sufficient}, "
            f"confidence={validated.confidence}, source={validated.reasoning_source}, "
            f"outcome={validated.status_outcome}"
        ),
        failure_reason=validated.failure_reason,
    )

    return {
        "current_node": "investigation_agent",
        "status": next_status,
        "failure_reason": validated.failure_reason,
        "finding_context": finding_context,
        "evidence_summary": evidence_summary_payload,
        "root_cause_hypothesis": validated.primary_hypothesis,
        "investigation_confidence": validated.confidence,
        "sufficient_evidence": validated.evidence_sufficient,
        "retrieval_attempts": attempts,
        "investigation_report_id": report_id,
    }
