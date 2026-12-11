"""Smoke tests for StockSentinel AI 2.0 LangGraph Multi-Agent Foundation."""

from fastapi.testclient import TestClient
from app.main import app
from app.db.database import SessionLocal, init_db
from app.db.models import DailyRecord, Finding, SKU, Store


client = TestClient(app)


def _seed_test_finding() -> tuple[str, int]:
    init_db()
    db = SessionLocal()
    try:
        store = db.query(Store).filter(Store.store_id == "STR-TEST-20").first()
        if not store:
            store = Store(store_id="STR-TEST-20", name="Test Store 2.0", city_tier="Tier-1", format="Hyper")
            db.add(store)

        sku = db.query(SKU).filter(SKU.sku_id == "SKU-TEST-20").first()
        if not sku:
            sku = SKU(sku_id="SKU-TEST-20", name="Test Espresso 250g", category="Beverages", price=250.0, shelf_bay="B-12")
            db.add(sku)

        from datetime import date, timedelta
        base_dt = date(2026, 9, 21)
        for day_idx in range(10):
            d_str = (base_dt + timedelta(days=day_idx)).isoformat()
            rec = (
                db.query(DailyRecord)
                .filter(DailyRecord.store_id == "STR-TEST-20", DailyRecord.sku_id == "SKU-TEST-20", DailyRecord.date == d_str)
                .first()
            )
            if not rec:
                rec = DailyRecord(
                    store_id="STR-TEST-20",
                    sku_id="SKU-TEST-20",
                    date=d_str,
                    sales=3 if day_idx < 5 else 0,
                    on_hand_stock=18,
                    is_promotion=False,
                    is_holiday=False,
                )
                db.add(rec)

        from app.db.models import Scan
        scan = db.query(Scan).filter(Scan.scan_id == "SCAN-TEST-20").first()
        if not scan:
            scan = Scan(
                scan_id="SCAN-TEST-20",
                evaluation_date="2026-09-30",
                stores_covered=1,
                total_evaluated=1,
                flagged_count=1,
                status="completed",
            )
            db.add(scan)

        finding = db.query(Finding).filter(Finding.finding_id == "FND-TEST-20").first()
        if not finding:
            finding = Finding(
                finding_id="FND-TEST-20",
                scan_id="SCAN-TEST-20",
                store_id="STR-TEST-20",
                sku_id="SKU-TEST-20",
                rank=1,
                evaluation_date="2026-09-30",
                recorded_stock=18,
                consecutive_zero_days=5,
                historical_daily_velocity=3.0,
                confidence_score=96.5,
                severity="CRITICAL",
                anomaly_type="phantom_stockout",
                explanation="Test phantom stockout",
                status="pending",
                time_series_json="[]",
            )
            db.add(finding)
        db.commit()
        latest_rec = (
            db.query(DailyRecord)
            .filter(DailyRecord.store_id == "STR-TEST-20", DailyRecord.sku_id == "SKU-TEST-20", DailyRecord.date == "2026-09-30")
            .first()
        )
        return finding.finding_id, (latest_rec.on_hand_stock if latest_rec else 18)
    finally:
        db.close()


def test_agent_run_approve_and_task_lifecycle():
    finding_id, initial_stock = _seed_test_finding()

    # 1. Start AgentRun -> pauses at Human Approval Gateway
    res = client.post(f"/api/findings/{finding_id}/agent-runs", json={"actor": "mgr_alice", "actor_role": "store_manager"})
    assert res.status_code == 200, res.text
    data = res.json()
    run_id = data["agent_run_id"]
    assert data["status"] == "awaiting_approval"
    assert data["investigation_report"] is not None
    assert data["recommendation"] is not None
    assert data["recommendation"]["requires_human_approval"] is True
    assert len(data["events"]) >= 2

    # 2. GET AgentRun status
    get_res = client.get(f"/api/agent-runs/{run_id}")
    assert get_res.status_code == 200
    assert get_res.json()["agent_run_id"] == run_id

    # 3. Approve -> resumes through Operations Agent -> Monitoring Agent -> completed
    apr_res = client.post(
        f"/api/agent-runs/{run_id}/approval",
        json={"decision": "approved", "actor": "mgr_alice", "actor_role": "store_manager", "notes": "Verified bay B-12"},
    )
    assert apr_res.status_code == 200, apr_res.text
    apr_data = apr_res.json()
    assert apr_data["status"] == "completed"
    assert apr_data["approval"]["decision"] == "approved"
    assert len(apr_data["tasks"]) == 1
    task_id = apr_data["tasks"][0]["task_id"]
    assert len(apr_data["feedback"]) >= 1

    # 4. Update task status -> in_progress -> completed
    t1 = client.post(f"/api/tasks/{task_id}/status", json={"status": "in_progress", "actor": "assoc_bob"})
    assert t1.status_code == 200
    assert t1.json()["status"] == "in_progress"

    t2 = client.post(
        f"/api/tasks/{task_id}/status",
        json={"status": "completed", "actor": "assoc_bob", "recovered_units": 12, "notes": "Restocked from riser"},
    )
    assert t2.status_code == 200
    assert t2.json()["status"] == "completed"

    # 5. Invalid transition rejected
    t_bad = client.post(f"/api/tasks/{task_id}/status", json={"status": "pending", "actor": "assoc_bob"})
    assert t_bad.status_code == 400

    # 6. Safety boundary: DailyRecord stock untouched
    db = SessionLocal()
    try:
        rec = db.query(DailyRecord).filter(DailyRecord.store_id == "STR-TEST-20", DailyRecord.sku_id == "SKU-TEST-20").first()
        assert rec is not None
        assert rec.on_hand_stock == initial_stock
    finally:
        db.close()


def test_agent_run_rejection_path():
    finding_id, _ = _seed_test_finding()
    res = client.post(f"/api/findings/{finding_id}/agent-runs", json={"actor": "mgr_alice", "actor_role": "store_manager"})
    assert res.status_code == 200
    run_id = res.json()["agent_run_id"]

    rej_res = client.post(
        f"/api/agent-runs/{run_id}/approval",
        json={"decision": "rejected", "actor": "mgr_alice", "actor_role": "store_manager", "notes": "False alarm"},
    )
    assert rej_res.status_code == 200, rej_res.text
    rej_data = rej_res.json()
    assert rej_data["status"] == "rejected"
    assert len(rej_data["tasks"]) == 0
    assert rej_data["feedback"][0]["outcome"] == "rejected_by_human"


def test_agent_run_modify_and_task_update_endpoint():
    finding_id, _ = _seed_test_finding()
    res = client.post(f"/api/findings/{finding_id}/agent-runs", json={"actor": "mgr_alice", "actor_role": "store_manager"})
    assert res.status_code == 200
    run_id = res.json()["agent_run_id"]

    # List by finding
    list_res = client.get(f"/api/findings/{finding_id}/agent-runs")
    assert list_res.status_code == 200
    assert any(r["agent_run_id"] == run_id for r in list_res.json())

    # Modify action at Human Approval Gateway
    mod_res = client.post(
        f"/api/agent-runs/{run_id}/approval",
        json={
            "decision": "modified",
            "actor": "mgr_alice",
            "actor_role": "regional_lead",
            "modified_action": "promo_planogram_recheck",
            "notes": "Check endcap promo first",
        },
    )
    assert mod_res.status_code == 200, mod_res.text
    mod_data = mod_res.json()
    assert mod_data["status"] == "completed"
    assert mod_data["tasks"][0]["action_type"] == "promo_planogram_recheck"

    # Task update via /api/agent-runs/{run_id}/task-update -> failed (unresolved feedback)
    t_fail = client.post(
        f"/api/agent-runs/{run_id}/task-update",
        json={"status": "failed", "actor": "assoc_bob", "notes": "Bay locked for audit"},
    )
    assert t_fail.status_code == 200
    assert t_fail.json()["status"] == "failed"


def test_authorization_and_double_approval_rejected():
    finding_id, _ = _seed_test_finding()
    res = client.post(f"/api/findings/{finding_id}/agent-runs", json={"actor": "mgr_alice", "actor_role": "store_manager"})
    run_id = res.json()["agent_run_id"]

    # Unauthorized role rejected by Pydantic/gateway (422 or 403)
    bad_role = client.post(
        f"/api/agent-runs/{run_id}/approval",
        json={"decision": "approved", "actor": "bob", "actor_role": "store_associate"},
    )
    assert bad_role.status_code in (403, 422)

    # Valid approval succeeds, second approval fails with 400
    ok = client.post(
        f"/api/agent-runs/{run_id}/approval",
        json={"decision": "approved", "actor": "mgr_alice", "actor_role": "store_manager"},
    )
    assert ok.status_code == 200
    dup = client.post(
        f"/api/agent-runs/{run_id}/approval",
        json={"decision": "rejected", "actor": "mgr_alice", "actor_role": "store_manager"},
    )
    assert dup.status_code == 400


def test_sqlite_checkpointer_restart_persistence():
    import sqlite3
    from langgraph.checkpoint.sqlite import SqliteSaver
    from app.agents import graph as graph_mod

    finding_id, _ = _seed_test_finding()
    res = client.post(f"/api/findings/{finding_id}/agent-runs", json={"actor": "mgr_alice", "actor_role": "store_manager"})
    assert res.status_code == 200
    run_id = res.json()["agent_run_id"]

    # Simulate a process restart by opening a fresh SqliteSaver connection to the checkpoint DB
    fresh_conn = sqlite3.connect(str(graph_mod._CHECKPOINT_DB), check_same_thread=False)
    fresh_saver = SqliteSaver(fresh_conn)
    saved = fresh_saver.get({"configurable": {"thread_id": run_id}})
    fresh_conn.close()
    assert saved is not None
    assert saved["channel_values"]["finding_id"] == finding_id
    assert saved["channel_values"]["status"] == "awaiting_approval"
