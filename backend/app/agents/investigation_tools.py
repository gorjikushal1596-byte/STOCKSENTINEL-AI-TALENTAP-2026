"""Strictly read-only backend tools for the StockSentinel AI 2.0 Investigation Agent.

All tools execute read-only SQLAlchemy SELECT queries against verified backend tables
(`Finding`, `Store`, `SKU`, `DailyRecord`, `Scan`), validate identifiers, return typed
Pydantic structures with explicit missing-data indicators, and produce concise
`tool_input_summary` and `tool_result_summary` strings for auditability.

Safety Boundaries:
- Never executes INSERT, UPDATE, DELETE, or commit operations.
- Never reads `GroundTruthLabel` (zero label leakage).
- Never mutates inventory stock quantities, sales, or financial figures.
"""

from datetime import datetime, timedelta
import re
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import and_, desc, select
from sqlalchemy.orm import Session

from app.db.models import DailyRecord, Finding, SKU, Store

_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class InventoryHistoryPoint(BaseModel):
    """Single day of verified ledger stock telemetry."""

    date: str
    on_hand_stock: int
    is_promotion: bool = False
    is_holiday: bool = False


class SalesEvidencePoint(BaseModel):
    """Single day of verified sales and stock telemetry."""

    date: str
    sales: int
    on_hand_stock: int
    is_promotion: bool = False
    is_holiday: bool = False


class FindingDetailsResult(BaseModel):
    """Typed read-only output for `get_finding_details`."""

    found: bool
    valid_id: bool = True
    finding_id: str
    scan_id: str | None = None
    dataset_id: str | None = None
    store_id: str | None = None
    sku_id: str | None = None
    evaluation_date: str | None = None
    recorded_stock: int | None = None
    consecutive_zero_days: int | None = None
    historical_daily_velocity: float | None = None
    confidence_score: float | None = None
    severity: str | None = None
    anomaly_type: str | None = None
    explanation: str | None = None
    status: str | None = None
    unit_price: float | None = None
    sku_name: str | None = None
    sku_category: str | None = None
    shelf_bay: str | None = None
    sku_status: str | None = None
    store_name: str | None = None
    missing_data_indicators: list[str] = Field(default_factory=list)
    tool_input_summary: str
    tool_result_summary: str


class InventoryHistoryResult(BaseModel):
    """Typed read-only output for `get_inventory_history`."""

    found: bool
    valid_id: bool = True
    store_id: str
    sku_id: str
    end_date: str | None = None
    limit_days: int = 30
    record_count: int = 0
    latest_date: str | None = None
    latest_on_hand_stock: int | None = None
    min_stock: int | None = None
    max_stock: int | None = None
    positive_stock_days: int = 0
    zero_stock_days: int = 0
    history: list[InventoryHistoryPoint] = Field(default_factory=list)
    missing_data_indicators: list[str] = Field(default_factory=list)
    tool_input_summary: str
    tool_result_summary: str


class SalesEvidenceResult(BaseModel):
    """Typed read-only output for `get_sales_evidence`."""

    found: bool
    valid_id: bool = True
    store_id: str
    sku_id: str
    end_date: str | None = None
    limit_days: int = 30
    record_count: int = 0
    total_sales: int = 0
    avg_daily_sales: float = 0.0
    baseline_in_stock_velocity: float = 0.0
    consecutive_zero_sales_days: int = 0
    holiday_zero_days: int = 0
    promo_during_zero_days: bool = False
    last_sale_date: str | None = None
    last_sale_units: int | None = None
    sales_history: list[SalesEvidencePoint] = Field(default_factory=list)
    missing_data_indicators: list[str] = Field(default_factory=list)
    tool_input_summary: str
    tool_result_summary: str


class StoreInformationResult(BaseModel):
    """Typed read-only output for `get_store_information`."""

    found: bool
    valid_id: bool = True
    store_id: str
    store_name: str | None = None
    city_tier: str | None = None
    format: str | None = None
    size_sqft: int | None = None
    dataset_id: str | None = None
    evaluation_date: str | None = None
    active_sku_count: int = 0
    promotion_days_in_window: int = 0
    holiday_days_in_window: int = 0
    is_promotion_on_eval_date: bool | None = None
    is_holiday_on_eval_date: bool | None = None
    recent_store_total_sales: int = 0
    missing_data_indicators: list[str] = Field(default_factory=list)
    tool_input_summary: str
    tool_result_summary: str


def _validate_identifier(value: Any, label: str, max_len: int = 64) -> tuple[bool, str, str | None]:
    """Validates an ID string without mutating state."""
    if not isinstance(value, str):
        return False, "", f"Invalid {label}: expected non-empty string."
    cleaned = value.strip()
    if not cleaned or len(cleaned) > max_len or not _ID_PATTERN.match(cleaned):
        return False, cleaned, f"Invalid {label} format: '{cleaned[:32]}'."
    return True, cleaned, None


def _validate_optional_date(value: str | None) -> tuple[bool, str | None, str | None]:
    """Validates an optional YYYY-MM-DD date string."""
    if value is None:
        return True, None, None
    cleaned = value.strip()
    if not _DATE_PATTERN.match(cleaned):
        return False, None, f"Invalid date format: '{cleaned}' (expected YYYY-MM-DD)."
    try:
        datetime.strptime(cleaned, "%Y-%m-%d")
    except ValueError:
        return False, None, f"Invalid calendar date: '{cleaned}'."
    return True, cleaned, None


def _fetch_daily_records_readonly(
    db: Session,
    *,
    store_id: str,
    sku_id: str,
    end_date: str | None = None,
    limit_days: int = 30,
    dataset_id: str | None = None,
) -> list[DailyRecord]:
    """Executes a strictly read-only SELECT query for chronological DailyRecord rows."""
    safe_limit = max(1, min(int(limit_days), 180))
    conditions = [
        DailyRecord.store_id == store_id,
        DailyRecord.sku_id == sku_id,
    ]
    if end_date:
        conditions.append(DailyRecord.date <= end_date)
    if dataset_id:
        conditions.append(DailyRecord.dataset_id == dataset_id)

    stmt = (
        select(DailyRecord)
        .where(and_(*conditions))
        .order_by(desc(DailyRecord.date))
        .limit(safe_limit)
    )
    records = list(db.scalars(stmt).all())
    records.reverse()
    return records


def get_finding_details(db: Session, finding_id: str) -> FindingDetailsResult:
    """Read-only tool 1: retrieve flagged anomaly candidate details and SKU/Store links."""
    valid, clean_id, err = _validate_identifier(finding_id, "finding_id", max_len=64)
    input_summary = f"finding_id={clean_id or repr(finding_id)}"
    if not valid:
        return FindingDetailsResult(
            found=False,
            valid_id=False,
            finding_id=clean_id,
            missing_data_indicators=[err or "Invalid finding_id."],
            tool_input_summary=input_summary,
            tool_result_summary="found=False, valid_id=False",
        )

    stmt = select(Finding).where(Finding.finding_id == clean_id)
    finding = db.scalars(stmt).first()
    if not finding:
        return FindingDetailsResult(
            found=False,
            valid_id=True,
            finding_id=clean_id,
            missing_data_indicators=[f"Finding '{clean_id}' not found in verified store."],
            tool_input_summary=input_summary,
            tool_result_summary="found=False, missing=finding_record",
        )

    sku = finding.sku or db.get(SKU, finding.sku_id)
    store = finding.store or db.get(Store, finding.store_id)
    missing: list[str] = []
    if not store:
        missing.append(f"Store metadata missing for store_id='{finding.store_id}'.")
    if not sku:
        missing.append(f"SKU metadata missing for sku_id='{finding.sku_id}'.")
    elif sku.price is None:
        missing.append(f"SKU unit price missing for sku_id='{finding.sku_id}'.")

    result_summary = (
        f"found=True, store={finding.store_id}, sku={finding.sku_id}, "
        f"stock={finding.recorded_stock}, zero_days={finding.consecutive_zero_days}, "
        f"severity={finding.severity}"
    )
    return FindingDetailsResult(
        found=True,
        valid_id=True,
        finding_id=finding.finding_id,
        scan_id=finding.scan_id,
        dataset_id=finding.dataset_id,
        store_id=finding.store_id,
        sku_id=finding.sku_id,
        evaluation_date=finding.evaluation_date,
        recorded_stock=finding.recorded_stock,
        consecutive_zero_days=finding.consecutive_zero_days,
        historical_daily_velocity=finding.historical_daily_velocity,
        confidence_score=finding.confidence_score,
        severity=finding.severity,
        anomaly_type=finding.anomaly_type,
        explanation=finding.explanation,
        status=finding.status,
        unit_price=float(sku.price) if sku and sku.price is not None else None,
        sku_name=sku.name if sku else None,
        sku_category=sku.category if sku else None,
        shelf_bay=sku.shelf_bay if sku else None,
        sku_status=sku.status if sku else None,
        store_name=store.name if store else None,
        missing_data_indicators=missing,
        tool_input_summary=input_summary,
        tool_result_summary=result_summary,
    )


def get_inventory_history(
    db: Session,
    store_id: str,
    sku_id: str,
    *,
    end_date: str | None = None,
    limit_days: int = 30,
    dataset_id: str | None = None,
) -> InventoryHistoryResult:
    """Read-only tool 2: retrieve recorded on-hand inventory history for a store-SKU pair."""
    valid_store, clean_store, err_store = _validate_identifier(store_id, "store_id", max_len=32)
    valid_sku, clean_sku, err_sku = _validate_identifier(sku_id, "sku_id", max_len=32)
    valid_date, clean_date, err_date = _validate_optional_date(end_date)

    input_summary = f"store_id={clean_store}, sku_id={clean_sku}, end_date={clean_date}, limit_days={limit_days}"
    errors = [e for e in (err_store, err_sku, err_date) if e]
    if not (valid_store and valid_sku and valid_date):
        return InventoryHistoryResult(
            found=False,
            valid_id=False,
            store_id=clean_store,
            sku_id=clean_sku,
            end_date=clean_date,
            limit_days=limit_days,
            missing_data_indicators=errors,
            tool_input_summary=input_summary,
            tool_result_summary="found=False, valid_id=False",
        )

    records = _fetch_daily_records_readonly(
        db,
        store_id=clean_store,
        sku_id=clean_sku,
        end_date=clean_date,
        limit_days=limit_days,
        dataset_id=dataset_id,
    )
    if not records:
        return InventoryHistoryResult(
            found=False,
            valid_id=True,
            store_id=clean_store,
            sku_id=clean_sku,
            end_date=clean_date,
            limit_days=limit_days,
            missing_data_indicators=[
                f"No DailyRecord inventory history found for store='{clean_store}', sku='{clean_sku}'."
            ],
            tool_input_summary=input_summary,
            tool_result_summary="found=False, record_count=0",
        )

    stocks = [int(r.on_hand_stock) for r in records]
    history = [
        InventoryHistoryPoint(
            date=r.date,
            on_hand_stock=int(r.on_hand_stock),
            is_promotion=bool(r.is_promotion),
            is_holiday=bool(r.is_holiday),
        )
        for r in records
    ]
    missing: list[str] = []
    if len(records) < 3:
        missing.append(f"Sparse inventory history: only {len(records)} daily record(s) available.")
    if clean_date and records[-1].date != clean_date:
        missing.append(f"No DailyRecord exactly on evaluation_date '{clean_date}'; latest is '{records[-1].date}'.")

    result_summary = (
        f"found=True, records={len(records)}, latest_date={records[-1].date}, "
        f"latest_stock={stocks[-1]}, min={min(stocks)}, max={max(stocks)}"
    )
    return InventoryHistoryResult(
        found=True,
        valid_id=True,
        store_id=clean_store,
        sku_id=clean_sku,
        end_date=clean_date,
        limit_days=limit_days,
        record_count=len(records),
        latest_date=records[-1].date,
        latest_on_hand_stock=stocks[-1],
        min_stock=min(stocks),
        max_stock=max(stocks),
        positive_stock_days=sum(1 for s in stocks if s > 0),
        zero_stock_days=sum(1 for s in stocks if s <= 0),
        history=history,
        missing_data_indicators=missing,
        tool_input_summary=input_summary,
        tool_result_summary=result_summary,
    )


def get_sales_evidence(
    db: Session,
    store_id: str,
    sku_id: str,
    *,
    end_date: str | None = None,
    limit_days: int = 30,
    dataset_id: str | None = None,
) -> SalesEvidenceResult:
    """Read-only tool 3: retrieve sales history and consecutive zero-sales evidence."""
    valid_store, clean_store, err_store = _validate_identifier(store_id, "store_id", max_len=32)
    valid_sku, clean_sku, err_sku = _validate_identifier(sku_id, "sku_id", max_len=32)
    valid_date, clean_date, err_date = _validate_optional_date(end_date)

    input_summary = f"store_id={clean_store}, sku_id={clean_sku}, end_date={clean_date}, limit_days={limit_days}"
    errors = [e for e in (err_store, err_sku, err_date) if e]
    if not (valid_store and valid_sku and valid_date):
        return SalesEvidenceResult(
            found=False,
            valid_id=False,
            store_id=clean_store,
            sku_id=clean_sku,
            end_date=clean_date,
            limit_days=limit_days,
            missing_data_indicators=errors,
            tool_input_summary=input_summary,
            tool_result_summary="found=False, valid_id=False",
        )

    records = _fetch_daily_records_readonly(
        db,
        store_id=clean_store,
        sku_id=clean_sku,
        end_date=clean_date,
        limit_days=limit_days,
        dataset_id=dataset_id,
    )
    if not records:
        return SalesEvidenceResult(
            found=False,
            valid_id=True,
            store_id=clean_store,
            sku_id=clean_sku,
            end_date=clean_date,
            limit_days=limit_days,
            missing_data_indicators=[
                f"No DailyRecord sales history found for store='{clean_store}', sku='{clean_sku}'."
            ],
            tool_input_summary=input_summary,
            tool_result_summary="found=False, record_count=0",
        )

    # Compute trailing contiguous zero-sales streak while recorded stock remained positive
    consecutive_zero_days = 0
    holiday_zero_days = 0
    promo_during_zero = False
    expected_dt = datetime.strptime(records[-1].date, "%Y-%m-%d").date()

    for rec in reversed(records):
        rec_dt = datetime.strptime(rec.date, "%Y-%m-%d").date()
        if rec_dt != expected_dt:
            break
        if rec.sales == 0 and rec.on_hand_stock > 0:
            consecutive_zero_days += 1
            if rec.is_holiday:
                holiday_zero_days += 1
            if rec.is_promotion:
                promo_during_zero = True
            expected_dt = expected_dt - timedelta(days=1)
        else:
            break

    prior_records = records[:-consecutive_zero_days] if consecutive_zero_days > 0 else records
    in_stock_prior = [r for r in prior_records if r.on_hand_stock > 0]
    if in_stock_prior:
        baseline_velocity = round(sum(r.sales for r in in_stock_prior) / len(in_stock_prior), 4)
    else:
        baseline_velocity = round(sum(r.sales for r in records) / len(records), 4)

    last_sale_rec = next((r for r in reversed(records) if r.sales > 0), None)
    total_sales = sum(int(r.sales) for r in records)
    avg_sales = round(total_sales / len(records), 4)

    missing: list[str] = []
    if len(records) < 3:
        missing.append(f"Limited sales window: only {len(records)} daily record(s) available.")
    if last_sale_rec is None:
        missing.append("No positive sales events observed within the retrieved history window.")

    sales_history = [
        SalesEvidencePoint(
            date=r.date,
            sales=int(r.sales),
            on_hand_stock=int(r.on_hand_stock),
            is_promotion=bool(r.is_promotion),
            is_holiday=bool(r.is_holiday),
        )
        for r in records
    ]

    result_summary = (
        f"found=True, records={len(records)}, total_sales={total_sales}, "
        f"zero_streak={consecutive_zero_days}, baseline_vel={baseline_velocity}"
    )
    return SalesEvidenceResult(
        found=True,
        valid_id=True,
        store_id=clean_store,
        sku_id=clean_sku,
        end_date=clean_date,
        limit_days=limit_days,
        record_count=len(records),
        total_sales=total_sales,
        avg_daily_sales=avg_sales,
        baseline_in_stock_velocity=baseline_velocity,
        consecutive_zero_sales_days=consecutive_zero_days,
        holiday_zero_days=holiday_zero_days,
        promo_during_zero_days=promo_during_zero,
        last_sale_date=last_sale_rec.date if last_sale_rec else None,
        last_sale_units=int(last_sale_rec.sales) if last_sale_rec else None,
        sales_history=sales_history,
        missing_data_indicators=missing,
        tool_input_summary=input_summary,
        tool_result_summary=result_summary,
    )


def get_store_information(
    db: Session,
    store_id: str,
    *,
    evaluation_date: str | None = None,
    lookback_days: int = 14,
    dataset_id: str | None = None,
) -> StoreInformationResult:
    """Read-only tool 4: retrieve store master metadata and promotion/holiday context."""
    valid_store, clean_store, err_store = _validate_identifier(store_id, "store_id", max_len=32)
    valid_date, clean_date, err_date = _validate_optional_date(evaluation_date)

    input_summary = f"store_id={clean_store}, evaluation_date={clean_date}, lookback_days={lookback_days}"
    errors = [e for e in (err_store, err_date) if e]
    if not (valid_store and valid_date):
        return StoreInformationResult(
            found=False,
            valid_id=False,
            store_id=clean_store,
            evaluation_date=clean_date,
            missing_data_indicators=errors,
            tool_input_summary=input_summary,
            tool_result_summary="found=False, valid_id=False",
        )

    store = db.scalars(select(Store).where(Store.store_id == clean_store)).first()
    if not store:
        return StoreInformationResult(
            found=False,
            valid_id=True,
            store_id=clean_store,
            evaluation_date=clean_date,
            missing_data_indicators=[f"Store '{clean_store}' not found in verified store master."],
            tool_input_summary=input_summary,
            tool_result_summary="found=False, missing=store_master",
        )

    conditions = [DailyRecord.store_id == clean_store]
    if dataset_id:
        conditions.append(DailyRecord.dataset_id == dataset_id)
    if clean_date:
        conditions.append(DailyRecord.date <= clean_date)
        start_dt = datetime.strptime(clean_date, "%Y-%m-%d").date() - timedelta(days=max(1, lookback_days) - 1)
        conditions.append(DailyRecord.date >= start_dt.strftime("%Y-%m-%d"))

    store_records = list(db.scalars(select(DailyRecord).where(and_(*conditions))).all())
    active_skus = {r.sku_id for r in store_records}
    promo_dates = {r.date for r in store_records if r.is_promotion}
    holiday_dates = {r.date for r in store_records if r.is_holiday}
    eval_records = [r for r in store_records if clean_date and r.date == clean_date]

    missing: list[str] = []
    if not store_records:
        missing.append(f"No recent store-level DailyRecord telemetry found for store '{clean_store}'.")

    result_summary = (
        f"found=True, tier={store.city_tier}, format={store.format}, "
        f"active_skus={len(active_skus)}, promo_days={len(promo_dates)}, holiday_days={len(holiday_dates)}"
    )
    return StoreInformationResult(
        found=True,
        valid_id=True,
        store_id=store.store_id,
        store_name=store.name,
        city_tier=store.city_tier,
        format=store.format,
        size_sqft=store.size_sqft,
        dataset_id=store.dataset_id,
        evaluation_date=clean_date,
        active_sku_count=len(active_skus),
        promotion_days_in_window=len(promo_dates),
        holiday_days_in_window=len(holiday_dates),
        is_promotion_on_eval_date=any(r.is_promotion for r in eval_records) if eval_records else None,
        is_holiday_on_eval_date=any(r.is_holiday for r in eval_records) if eval_records else None,
        recent_store_total_sales=sum(int(r.sales) for r in store_records),
        missing_data_indicators=missing,
        tool_input_summary=input_summary,
        tool_result_summary=result_summary,
    )
