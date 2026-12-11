"""Phase 2 Integration & Safety Tests for Dhanush's Operations Agent."""

import json
import re
from pathlib import Path
from fastapi.testclient import TestClient
from sqlalchemy import event

from app.main import app
from app.db.database import SessionLocal, engine, init_db
from app.db.models import DailyRecord, ExecutionEvent, Finding, OperationalTask, SKU, Scan, Store


client = TestClient(app)


def _seed_phase2_finding(suffix: str = "P2") -> tuple[str, int, int]:
    init_db()
    db = SessionLocal()
    try:
        store_id = f"STR-{suffix}"
        sku_id = f"SKU-{suffix}"
        scan_id = f"SCAN-{suffix}"
        finding_id = f"FND-{suffix}"

        if not db.query(Store).filter(Store.store_id == store_id).first():
            db.add(Store(store_id=store_id, name=f"Phase2 Store {suffix}", city_tier="Tier-1", format="Hyper"))

        if not db.query(SKU).filter(SKU.sku_id == sku_id).first():
            db.add(SKU(sku_id=sku_id, name="Phase2 Roast Coffee 500g", category="Beverages", price=320.0, shelf_bay="A-04"))

        from datetime import date, timedelta
        base_dt = date(2026, 9, 21)
        rec = None
        for day_idx in range(10):
            d_str = (base_dt + timedelta(days=day_idx)).isoformat()
            existing_rec = (
                db.query(DailyRecord)
                .filter(DailyRecord.store_id == store_id, DailyRecord.sku_id == sku_id, DailyRecord.date == d_str)
                .first()
            )
            if not existing_rec:
                existing_rec = DailyRecord(
                    store_id=store_id,
                    sku_id=sku_id,
                    date=d_str,
                    sales=3 if day_idx < 5 else 0,
                    on_hand_stock=24,
                    is_promotion=False,
                    is_holiday=False,
                )
                db.add(existing_rec)
            if d_str == "2026-09-30":
                rec = existing_rec

        if not db.query(Scan).filter(Scan.scan_id == scan_id).first():
            db.add(
                Scan(
                    scan_id=scan_id,
                    evaluation_date="2026-09-30",
                    stores_covered=1,
                    total_evaluated=1,
                    flagged_count=1,
                    status="completed",
                )
            )

        if not db.query(Finding).filter(Finding.finding_id == finding_id).first():
            db.add(
                Finding(
                    finding_id=finding_id,
                    scan_id=scan_id,
                    store_id=store_id,
                    sku_id=sku_id,
                    rank=1,
                    evaluation_date="2026-09-30",
                    recorded_stock=24,
                    consecutive_zero_days=6,
                    historical_daily_velocity=4.0,
                    confidence_score=97.0,
                    severity="CRITICAL",
                    anomaly_type="phantom_stockout",
                    explanation="Phase 2 test phantom stockout",
                    status="pending",
                    time_series_json="[]",
                )
            )
        db.commit()
        return finding_id, rec.on_hand_stock, rec.sales
    finally:
        db.close()


def test_manager_override_flow_and_audit_logging():
    finding_id, _, _ = _seed_phase2_finding("OVR")

    start_res = client.post(f"/api/findings/{finding_id}/agent-runs", json={"actor": "mgr_dhanush", "actor_role": "store_manager"})
    assert start_res.status_code == 200, start_res.text
    run_id = start_res.json()["agent_run_id"]
    assert start_res.json()["status"] == "awaiting_approval"

    mod_res = client.post(
        f"/api/agent-runs/{run_id}/approval",
        json={
            "decision": "MODIFIED",
            "actor": "mgr_dhanush",
            "actor_role": "store_manager",
            "notes": "Redirect to backroom audit",
            "manager_notes": "Check backroom pallet C-04 for misplaced stock",
            "override_parameters": {
                "action_type": "backroom_barcode_audit",
                "location": "backroom_zone_c",
                "assigned_role": "senior_associate",
                "instructions": "Scan pallet C-04 and verify shelf tag",
            },
        },
    )
    assert mod_res.status_code == 200, mod_res.text
    data = mod_res.json()
    assert data["status"] == "completed"
    assert data["approval"]["decision"] == "MODIFIED"
    assert len(data["tasks"]) == 1

    task = data["tasks"][0]
    assert task["action_type"] == "backroom_barcode_audit"
    assert task["location"] == "backroom_zone_c"
    assert task["assigned_role"] == "senior_associate"
    assert "Scan pallet C-04" in task["instructions"]
    assert "Check backroom pallet C-04" in task["instructions"]
    assert task["is_simulated"] is True

    # Verify audit event records both original recommendation and manager-modified parameters
    op_events = [e for e in data["events"] if e["actor"] == "operations_agent" and e["event_type"] == "node_transition"]
    assert len(op_events) == 1
    tool_in = json.loads(op_events[0]["tool_input_summary"])
    tool_out = json.loads(op_events[0]["tool_result_summary"])
    assert tool_in["manager_modified"] is True
    assert tool_in["original_recommendation"]["action_type"] == "shelf_audit_and_cycle_count"
    assert tool_out["final_task_parameters"]["action_type"] == "backroom_barcode_audit"
    assert tool_out["final_task_parameters"]["location"] == "backroom_zone_c"
    assert tool_out["is_simulated"] is True


def test_multi_scenario_simulation_and_rest_timeline():
    finding_id, _, _ = _seed_phase2_finding("SIM")

    # Scenario A via REST update-status
    r1 = client.post(f"/api/findings/{finding_id}/agent-runs", json={"actor": "mgr_alice", "actor_role": "store_manager"})
    run1 = r1.json()["agent_run_id"]
    a1 = client.post(f"/api/agent-runs/{run1}/approval", json={"decision": "approved", "actor": "mgr_alice", "actor_role": "store_manager"})
    task1_id = a1.json()["tasks"][0]["task_id"]

    # Manual progress update OPEN/IN_PROGRESS -> then Scenario A simulation
    p1 = client.post(f"/api/tasks/{task1_id}/update-status", json={"status": "IN_PROGRESS", "actor": "assoc_1"})
    assert p1.status_code == 200, p1.text
    assert p1.json()["task"]["status"] == "in_progress"
    assert p1.json()["is_simulated"] is True

    sim_a = client.post(
        f"/api/tasks/{task1_id}/update-status",
        json={"status": "COMPLETED", "actor": "assoc_1", "simulation_profile": "scenario_a"},
    )
    assert sim_a.status_code == 200, sim_a.text
    sim_a_data = sim_a.json()
    assert sim_a_data["task"]["status"] == "completed"
    assert sim_a_data["task"]["is_simulated"] is True
    assert sim_a_data["task"]["simulation_profile"] == "scenario_a_item_found"
    assert sim_a_data["task"]["failure_reason"] is None
    assert sim_a_data["monitoring_handoff"]["is_simulated"] is True
    assert sim_a_data["monitoring_handoff"]["task_status"] == "completed"

    # Scenario B (Discrepancy Found - Misplaced) via LangGraph run
    r2 = client.post(
        f"/api/findings/{finding_id}/agent-runs",
        json={"actor": "mgr_alice", "actor_role": "store_manager", "simulation_profile": "scenario_b"},
    )
    run2 = r2.json()["agent_run_id"]
    a2 = client.post(f"/api/agent-runs/{run2}/approval", json={"decision": "approved", "actor": "mgr_alice", "actor_role": "store_manager"})
    assert a2.status_code == 200, a2.text
    a2_data = a2.json()
    task2 = a2_data["tasks"][0]
    assert task2["status"] == "completed"
    assert task2["is_simulated"] is True
    assert task2["simulation_profile"] == "scenario_b_discrepancy_misplaced"
    assert "barcode" in (task2["outcome_notes"] or "").lower()

    tl2 = client.get(f"/api/tasks/{task2['task_id']}/timeline")
    assert tl2.status_code == 200, tl2.text
    tl2_data = tl2.json()
    assert tl2_data["is_simulated"] is True
    assert tl2_data["simulation_profile"] == "scenario_b_discrepancy_misplaced"
    stages = [entry["stage"] for entry in tl2_data["timeline"]]
    assert "approval_reference" in stages
    assert "task_creation" in stages
    assert "simulation_execution" in stages
    assert "outcome_handoff" in stages

    # Scenario C (Blocked / Item Missing) via LangGraph run
    r3 = client.post(
        f"/api/findings/{finding_id}/agent-runs",
        json={"actor": "mgr_alice", "actor_role": "store_manager", "simulation_profile": "scenario_c"},
    )
    run3 = r3.json()["agent_run_id"]
    a3 = client.post(f"/api/agent-runs/{run3}/approval", json={"decision": "approved", "actor": "mgr_alice", "actor_role": "store_manager"})
    assert a3.status_code == 200, a3.text
    a3_data = a3.json()
    task3 = a3_data["tasks"][0]
    assert task3["status"] == "failed"
    assert task3["is_simulated"] is True
    assert task3["simulation_profile"] == "scenario_c_blocked_missing"
    assert "phantom stock-out confirmed" in (task3["failure_reason"] or "").lower()
    assert a3_data["feedback"][0]["outcome"] == "unresolved"


def test_safety_assertions_no_inventory_mutations():
    finding_id, initial_stock, initial_sales = _seed_phase2_finding("SAFE")
    executed_sql: list[str] = []

    def _capture_sql(conn, cursor, statement, parameters, context, executemany):
        executed_sql.append(statement)

    event.listen(engine, "before_cursor_execute", _capture_sql)
    try:
        r = client.post(
            f"/api/findings/{finding_id}/agent-runs",
            json={"actor": "mgr_safe", "actor_role": "store_manager", "simulation_profile": "scenario_c"},
        )
        run_id = r.json()["agent_run_id"]
        apr = client.post(
            f"/api/agent-runs/{run_id}/approval",
            json={"decision": "MODIFIED", "actor": "mgr_safe", "actor_role": "store_manager", "manager_notes": "Safety check"},
        )
        assert apr.status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", _capture_sql)

    forbidden_tables = ("inventory_ledger", "stock_counts", "financial_records", "daily_records")
    for stmt in executed_sql:
        upper = stmt.strip().upper()
        if upper.startswith("UPDATE ") or upper.startswith("DELETE "):
            for tbl in forbidden_tables:
                assert tbl.upper() not in upper, f"Forbidden SQL mutation on {tbl}: {stmt}"

    # Verify DailyRecord stock & sales were never mutated
    db = SessionLocal()
    try:
        rec = (
            db.query(DailyRecord)
            .filter(DailyRecord.store_id == "STR-SAFE", DailyRecord.sku_id == "SKU-SAFE", DailyRecord.date == "2026-09-30")
            .first()
        )
        assert rec is not None
        assert rec.on_hand_stock == initial_stock
        assert rec.sales == initial_sales
    finally:
        db.close()

    # Static source check on Operations modules
    backend_root = Path(__file__).resolve().parent.parent
    for rel_path in (
        "app/agents/operations_agent.py",
        "app/adapters/simulation_adapter.py",
        "app/api/operations_router.py",
    ):
        src = (backend_root / rel_path).read_text(encoding="utf-8")
        for tbl in ("inventory_ledger", "stock_counts", "financial_records"):
            assert not re.search(rf"\b(UPDATE|DELETE)\b.*\b{tbl}\b", src, re.IGNORECASE), (
                f"Forbidden SQL statement referencing {tbl} in {rel_path}"
            )
