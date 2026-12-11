"""Unit and integration tests for Mohan's Investigation Agent & read-only tools."""

import json
from unittest.mock import MagicMock, patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import event

from app.agents.audit import new_id, utc_now
from app.agents.graph import build_stocksentinel_graph
from app.agents.investigation_agent import (
    LLMInvestigationOutput,
    ValidatedInvestigationReport,
    investigation_agent_node,
)
from app.agents.investigation_tools import (
    get_finding_details,
    get_inventory_history,
    get_sales_evidence,
    get_store_information,
)
from app.db.database import SessionLocal, init_db
from app.db.models import (
    AgentRun,
    DailyRecord,
    ExecutionEvent,
    Finding,
    InvestigationReport,
    ResolutionFeedback,
    SKU,
    Scan,
    Store,
)
from app.main import app

client = TestClient(app)


def _seed_case(
    *,
    suffix: str,
    recorded_stock: int = 24,
    consecutive_zero_days: int = 4,
    include_daily_records: bool = True,
    record_date_override: str | None = None,
    promo_on_eval: bool = True,
) -> dict[str, str]:
    """Seeds isolated store, SKU, scan, finding, and optional daily records for testing."""
    init_db()
    db = SessionLocal()
    try:
        store_id = f"STR-INV-{suffix}"
        sku_id = f"SKU-INV-{suffix}"
        scan_id = f"SCAN-INV-{suffix}"
        finding_id = f"FND-INV-{suffix}"

        if not db.get(Store, store_id):
            db.add(
                Store(
                    store_id=store_id,
                    name=f"Investigation Store {suffix}",
                    city_tier="Tier-1",
                    format="Hypermarket",
                    size_sqft=52000,
                )
            )

        if not db.get(SKU, sku_id):
            db.add(
                SKU(
                    sku_id=sku_id,
                    name=f"Arabica Roast {suffix}",
                    category="Beverages",
                    price=320.0,
                    cost=180.0,
                    shelf_bay="Aisle 3-B",
                    status="active",
                )
            )

        if not db.get(Scan, scan_id):
            db.add(
                Scan(
                    scan_id=scan_id,
                    evaluation_date="2026-10-15",
                    stores_covered=1,
                    total_evaluated=1,
                    flagged_count=1,
                    status="completed",
                )
            )

        if include_daily_records:
            existing_rows = (
                db.query(DailyRecord)
                .filter(DailyRecord.store_id == store_id, DailyRecord.sku_id == sku_id)
                .count()
            )
            if existing_rows == 0:
                if record_date_override:
                    db.add(
                        DailyRecord(
                            store_id=store_id,
                            sku_id=sku_id,
                            date=record_date_override,
                            sales=0,
                            on_hand_stock=recorded_stock,
                            is_promotion=promo_on_eval,
                            is_holiday=False,
                        )
                    )
                else:
                    # 3 baseline positive-sales days + 4 consecutive zero-sales days ending 2026-10-15
                    rows = [
                        ("2026-10-09", 4, 36, False),
                        ("2026-10-10", 3, 33, False),
                        ("2026-10-11", 5, 28, False),
                        ("2026-10-12", 0, recorded_stock, promo_on_eval),
                        ("2026-10-13", 0, recorded_stock, promo_on_eval),
                        ("2026-10-14", 0, recorded_stock, promo_on_eval),
                        ("2026-10-15", 0, recorded_stock, promo_on_eval),
                    ]
                    for dt, sales, stock, promo in rows:
                        db.add(
                            DailyRecord(
                                store_id=store_id,
                                sku_id=sku_id,
                                date=dt,
                                sales=sales,
                                on_hand_stock=stock,
                                is_promotion=promo,
                                is_holiday=False,
                            )
                        )

        if not db.get(Finding, finding_id):
            db.add(
                Finding(
                    finding_id=finding_id,
                    scan_id=scan_id,
                    store_id=store_id,
                    sku_id=sku_id,
                    rank=1,
                    evaluation_date="2026-10-15",
                    recorded_stock=recorded_stock,
                    consecutive_zero_days=consecutive_zero_days,
                    historical_daily_velocity=4.0,
                    confidence_score=94.2,
                    severity="CRITICAL",
                    anomaly_type="phantom_stockout",
                    explanation="Positive ledger stock with 4 zero-sales days",
                    status="pending",
                    time_series_json="[]",
                )
            )
        db.commit()
        return {"store_id": store_id, "sku_id": sku_id, "scan_id": scan_id, "finding_id": finding_id}
    finally:
        db.close()


def _create_agent_run(db, finding_id: str) -> str:
    run_id = new_id("run")
    db.add(
        AgentRun(
            agent_run_id=run_id,
            finding_id=finding_id,
            status="running",
            current_node="investigation_agent",
            actor="tester",
            created_at=utc_now(),
            updated_at=utc_now(),
        )
    )
    db.commit()
    return run_id


def test_read_only_tools_validation_and_missing_indicators():
    """All 4 read-only tools validate IDs, return typed structures, and flag missing records."""
    ids = _seed_case(suffix="TOOLS1")
    db = SessionLocal()
    try:
        f_ok = get_finding_details(db, ids["finding_id"])
        assert f_ok.found is True
        assert f_ok.valid_id is True
        assert f_ok.store_id == ids["store_id"]
        assert "finding_id=" in f_ok.tool_input_summary
        assert "found=True" in f_ok.tool_result_summary

        inv_ok = get_inventory_history(db, ids["store_id"], ids["sku_id"], end_date="2026-10-15")
        assert inv_ok.found is True
        assert inv_ok.record_count == 7
        assert inv_ok.latest_on_hand_stock == 24
        assert inv_ok.min_stock == 24
        assert inv_ok.max_stock == 36

        sales_ok = get_sales_evidence(db, ids["store_id"], ids["sku_id"], end_date="2026-10-15")
        assert sales_ok.found is True
        assert sales_ok.consecutive_zero_sales_days == 4
        assert sales_ok.baseline_in_stock_velocity == 4.0
        assert sales_ok.promo_during_zero_days is True
        assert sales_ok.last_sale_date == "2026-10-11"

        store_ok = get_store_information(db, ids["store_id"], evaluation_date="2026-10-15")
        assert store_ok.found is True
        assert store_ok.city_tier == "Tier-1"
        assert store_ok.is_promotion_on_eval_date is True

        # Invalid IDs & missing records
        f_bad = get_finding_details(db, "invalid id with spaces!")
        assert f_bad.found is False
        assert f_bad.valid_id is False
        assert len(f_bad.missing_data_indicators) >= 1

        f_missing = get_finding_details(db, "FND-DOES-NOT-EXIST")
        assert f_missing.found is False
        assert f_missing.valid_id is True
        assert "not found" in f_missing.missing_data_indicators[0].lower()

        inv_missing = get_inventory_history(db, "STR-NONE", "SKU-NONE")
        assert inv_missing.found is False
        assert inv_missing.record_count == 0
        assert len(inv_missing.missing_data_indicators) >= 1

        sales_bad_date = get_sales_evidence(db, ids["store_id"], ids["sku_id"], end_date="bad-date")
        assert sales_bad_date.found is False
        assert sales_bad_date.valid_id is False

        store_missing = get_store_information(db, "STR-NOPE")
        assert store_missing.found is False
        assert store_missing.valid_id is True
    finally:
        db.close()


def test_successful_evidence_gathering_and_llm_validated_report():
    """Test 1: Successful evidence gathering -> valid InvestigationReport with hypotheses & sufficiency."""
    ids = _seed_case(suffix="SUCC1")
    db = SessionLocal()
    try:
        run_id = _create_agent_run(db, ids["finding_id"])
        mock_llm_payload = {
            "primary_hypothesis": "High-velocity SKU appears physically unavailable despite 24 ledger units.",
            "root_cause_hypotheses": [
                "Shelf misplacement in Aisle 3-B or riser storage.",
                "Unrecorded shrinkage or POS barcode obstruction.",
            ],
            "evidence_sufficient": True,
            "confidence": 93.5,
        }
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "choices": [{"message": {"content": json.dumps(mock_llm_payload)}}]
        }

        with patch.dict("os.environ", {"OMNIROUTE_ENABLED": "true", "OMNIROUTE_API_KEY": "test-key"}):
            with patch("httpx.Client.post", return_value=mock_resp):
                result = investigation_agent_node(
                    {
                        "agent_run_id": run_id,
                        "finding_id": ids["finding_id"],
                        "actor": "mgr_test",
                        "status": "running",
                        "retrieval_attempts": 0,
                    },
                    db,
                )

        assert result["sufficient_evidence"] is True
        assert result["status"] == "running"
        assert result["failure_reason"] is None
        assert result["retrieval_attempts"] == 1
        assert result["investigation_confidence"] == 93.5

        evidence = result["evidence_summary"]
        assert evidence["reasoning_source"] == "llm_validated"
        assert evidence["evidence_bundle"]["inventory_history"]["record_count"] == 7
        assert evidence["evidence_bundle"]["sales_evidence"]["consecutive_zero_sales_days"] == 4
        assert evidence["evidence_bundle"]["store_information"]["found"] is True
        assert len(evidence["root_cause_hypotheses"]) == 2
        # Grounding: hypotheses must remain framed as hypotheses, not confirmed shelf truth
        assert all("hypothesis" in h.lower() or "appears" in h.lower() or "suspected" in h.lower() for h in evidence["root_cause_hypotheses"])

        # Persisted InvestigationReport matches Pydantic schema
        persisted = db.get(InvestigationReport, result["investigation_report_id"])
        assert persisted is not None
        assert persisted.sufficient_evidence is True
        ValidatedInvestigationReport(
            finding_id=persisted.finding_id,
            evidence_bundle=evidence["evidence_bundle"],
            root_cause_hypotheses=evidence["root_cause_hypotheses"],
            primary_hypothesis=persisted.root_cause_hypothesis,
            evidence_sufficient=persisted.sufficient_evidence,
            confidence=persisted.confidence,
            retrieval_attempts=persisted.retrieval_attempts,
            status_outcome="proceed",
            reasoning_source="llm_validated",
            failure_reason=None,
        )

        # Tool call + node transition events logged with audit summaries
        events = db.query(ExecutionEvent).filter(ExecutionEvent.agent_run_id == run_id).all()
        tool_events = [e for e in events if e.event_type == "tool_call"]
        assert len(tool_events) == 4
        for te in tool_events:
            assert te.tool_input_summary
            assert te.tool_result_summary
    finally:
        db.close()


def test_insufficient_evidence_bounded_retry_and_needs_review_routing():
    """Test 2: Insufficient evidence routes through bounded retry (2 attempts) to safe 'needs_review'."""
    ids = _seed_case(suffix="INSUFF1", include_daily_records=False)

    with patch.dict("os.environ", {"OMNIROUTE_ENABLED": "false"}):
        res = client.post(
            f"/api/findings/{ids['finding_id']}/agent-runs",
            json={"actor": "mgr_mohan", "actor_role": "store_manager"},
        )
    assert res.status_code == 200, res.text
    data = res.json()
    run_id = data["agent_run_id"]

    # Graph should have routed: investigation_agent (attempt 1) -> investigation_agent (attempt 2) -> monitoring_agent
    assert data["status"] == "needs_review"
    assert data["current_node"] == "monitoring_agent"
    assert data["investigation_report"] is not None
    assert data["investigation_report"]["sufficient_evidence"] is False
    assert data["investigation_report"]["retrieval_attempts"] == 2
    assert "needs review" in data["investigation_report"]["root_cause_hypothesis"].lower()
    assert data["recommendation"] is None
    assert len(data["feedback"]) == 1
    assert data["feedback"][0]["outcome"] == "needs_review"

    # Verify bounded retry logged exactly 2 node transitions for investigation_agent
    node_transitions = [
        e for e in data["events"]
        if e["actor"] == "investigation_agent" and e["event_type"] == "node_transition"
    ]
    assert len(node_transitions) == 2


def test_bounded_retry_recovers_future_dated_records_when_within_expanded_window():
    """Bounded retry expands date window when standard end_date lookup finds zero records."""
    # Record exists on 2026-10-16 (after finding.evaluation_date 2026-10-15), so attempt 1 misses it,
    # while attempt 2 (expanded window without end_date cap) retrieves it!
    ids = _seed_case(suffix="RECOVER1", include_daily_records=True, record_date_override="2026-10-16")
    db = SessionLocal()
    try:
        run_id = _create_agent_run(db, ids["finding_id"])
        graph = build_stocksentinel_graph(db)
        with patch.dict("os.environ", {"OMNIROUTE_ENABLED": "false"}):
            final_state = graph.invoke(
                {
                    "agent_run_id": run_id,
                    "finding_id": ids["finding_id"],
                    "actor": "mgr_mohan",
                    "actor_role": "store_manager",
                    "status": "running",
                    "retrieval_attempts": 0,
                    "approval_decision": "pending",
                },
                config={"configurable": {"thread_id": run_id}},
            )
        assert final_state["retrieval_attempts"] == 2
        assert final_state["sufficient_evidence"] is True
        assert final_state["status"] == "awaiting_approval"
    finally:
        db.close()


def test_invalid_llm_schema_triggers_safe_deterministic_fallback():
    """Test 3: Invalid LLM JSON / schema output is caught by Pydantic and falls back safely."""
    ids = _seed_case(suffix="BADSCHEMA1")
    db = SessionLocal()
    try:
        for bad_content in (
            "not valid json at all",
            json.dumps({"primary_hypothesis": "Too short", "confidence": 250.0}),  # fails Pydantic bounds & missing fields
        ):
            run_id = _create_agent_run(db, ids["finding_id"])
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.json.return_value = {"choices": [{"message": {"content": bad_content}}]}

            with patch.dict("os.environ", {"OMNIROUTE_ENABLED": "true", "OMNIROUTE_API_KEY": "test-key"}):
                with patch("httpx.Client.post", return_value=mock_resp):
                    result = investigation_agent_node(
                        {
                            "agent_run_id": run_id,
                            "finding_id": ids["finding_id"],
                            "actor": "tester",
                            "status": "running",
                            "retrieval_attempts": 0,
                        },
                        db,
                    )

            assert result["sufficient_evidence"] is True
            assert result["failure_reason"] is not None
            assert result["failure_reason"].startswith("invalid_llm_schema:")
            assert result["evidence_summary"]["reasoning_source"] == "deterministic_fallback"
            assert result["investigation_report_id"] is not None
    finally:
        db.close()


def test_llm_service_error_and_timeout_fallback():
    """Test 4: LLM service timeout and HTTP errors produce a valid InvestigationReport with failure_reason."""
    ids = _seed_case(suffix="LLMFALL1")
    db = SessionLocal()
    try:
        # Case A: TimeoutException
        run_id_timeout = _create_agent_run(db, ids["finding_id"])
        with patch.dict("os.environ", {"OMNIROUTE_ENABLED": "true", "OMNIROUTE_API_KEY": "test-key"}):
            with patch("httpx.Client.post", side_effect=httpx.ReadTimeout("timed out")):
                res_timeout = investigation_agent_node(
                    {
                        "agent_run_id": run_id_timeout,
                        "finding_id": ids["finding_id"],
                        "actor": "tester",
                        "status": "running",
                        "retrieval_attempts": 0,
                    },
                    db,
                )

        assert res_timeout["failure_reason"].startswith("llm_timeout:")
        assert res_timeout["evidence_summary"]["reasoning_source"] == "deterministic_fallback"
        assert res_timeout["sufficient_evidence"] is True

        # Case B: HTTP 503 service failure
        run_id_http = _create_agent_run(db, ids["finding_id"])
        mock_503 = MagicMock()
        mock_503.status_code = 503
        with patch.dict("os.environ", {"OMNIROUTE_ENABLED": "true", "OMNIROUTE_API_KEY": "test-key"}):
            with patch("httpx.Client.post", return_value=mock_503):
                res_http = investigation_agent_node(
                    {
                        "agent_run_id": run_id_http,
                        "finding_id": ids["finding_id"],
                        "actor": "tester",
                        "status": "running",
                        "retrieval_attempts": 0,
                    },
                    db,
                )

        assert res_http["failure_reason"] == "llm_http_error: status=503"
        assert res_http["evidence_summary"]["reasoning_source"] == "deterministic_fallback"

        node_evt = (
            db.query(ExecutionEvent)
            .filter(ExecutionEvent.agent_run_id == run_id_http, ExecutionEvent.event_type == "node_transition")
            .first()
        )
        assert node_evt is not None
        assert node_evt.failure_reason == "llm_http_error: status=503"
    finally:
        db.close()


def test_read_only_guarantee_zero_operational_mutations():
    """Test 5: Read-only tools execute zero SQL writes; node never mutates operational/financial tables."""
    ids = _seed_case(suffix="READONLY1")
    db = SessionLocal()
    try:
        executed_sql: list[str] = []

        def _capture_sql(conn, cursor, statement, parameters, context, executemany):
            executed_sql.append(statement.strip().upper())

        event.listen(db.bind, "before_cursor_execute", _capture_sql)
        try:
            get_finding_details(db, ids["finding_id"])
            get_inventory_history(db, ids["store_id"], ids["sku_id"], end_date="2026-10-15")
            get_sales_evidence(db, ids["store_id"], ids["sku_id"], end_date="2026-10-15")
            get_store_information(db, ids["store_id"], evaluation_date="2026-10-15")
        finally:
            event.remove(db.bind, "before_cursor_execute", _capture_sql)

        assert len(executed_sql) >= 4
        for stmt in executed_sql:
            assert stmt.startswith("SELECT"), f"Non-SELECT SQL detected in read-only tools: {stmt}"

        # Snapshot operational & financial rows before running investigation_agent_node
        before_records = [
            (r.date, r.sales, r.on_hand_stock)
            for r in db.query(DailyRecord)
            .filter(DailyRecord.store_id == ids["store_id"], DailyRecord.sku_id == ids["sku_id"])
            .order_by(DailyRecord.date)
            .all()
        ]
        before_sku_price = db.get(SKU, ids["sku_id"]).price
        before_finding_status = db.get(Finding, ids["finding_id"]).status

        run_id = _create_agent_run(db, ids["finding_id"])
        with patch.dict("os.environ", {"OMNIROUTE_ENABLED": "false"}):
            investigation_agent_node(
                {
                    "agent_run_id": run_id,
                    "finding_id": ids["finding_id"],
                    "actor": "tester",
                    "status": "running",
                    "retrieval_attempts": 0,
                },
                db,
            )

        after_records = [
            (r.date, r.sales, r.on_hand_stock)
            for r in db.query(DailyRecord)
            .filter(DailyRecord.store_id == ids["store_id"], DailyRecord.sku_id == ids["sku_id"])
            .order_by(DailyRecord.date)
            .all()
        ]
        assert after_records == before_records
        assert db.get(SKU, ids["sku_id"]).price == before_sku_price
        assert db.get(Finding, ids["finding_id"]).status == before_finding_status
    finally:
        db.close()
