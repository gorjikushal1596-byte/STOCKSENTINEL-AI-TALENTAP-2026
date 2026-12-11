"""Rich Simulation Scenario Engine (Owned by Dhanush).

Provides deterministic, realistic retail simulation scenarios for judge testing
and Operations Agent execution without ever mutating inventory stock tables.
Every outcome payload explicitly carries `is_simulated=True` and `simulation_profile`.
"""

from typing import Literal
from pydantic import BaseModel, Field


SCENARIO_A = "scenario_a_item_found"
SCENARIO_B = "scenario_b_discrepancy_misplaced"
SCENARIO_C = "scenario_c_blocked_missing"

_PROFILE_ALIASES: dict[str, str] = {
    "a": SCENARIO_A,
    "scenario_a": SCENARIO_A,
    "scenario_a_item_found": SCENARIO_A,
    "item_found": SCENARIO_A,
    "success": SCENARIO_A,
    "default": SCENARIO_A,
    "b": SCENARIO_B,
    "scenario_b": SCENARIO_B,
    "scenario_b_discrepancy_misplaced": SCENARIO_B,
    "discrepancy": SCENARIO_B,
    "discrepancy_found": SCENARIO_B,
    "misplaced": SCENARIO_B,
    "c": SCENARIO_C,
    "scenario_c": SCENARIO_C,
    "scenario_c_blocked_missing": SCENARIO_C,
    "blocked": SCENARIO_C,
    "item_missing": SCENARIO_C,
    "missing": SCENARIO_C,
    "failed": SCENARIO_C,
}


class SimulationOutcome(BaseModel):
    """Structured outcome returned by the simulation scenario engine."""

    is_simulated: Literal[True] = True
    simulation_profile: str
    task_status: Literal["completed", "failed"]
    outcome_code: Literal["COMPLETED", "FAILED", "BLOCKED"]
    finding_id: str
    location_checked: str
    ledger_count: int
    physical_count: int | None = None
    discrepancy_detected: bool = False
    barcode_issue_flagged: bool = False
    outcome_notes: str
    failure_reason: str | None = None
    simulation_summary: str = Field(default="")


def normalize_simulation_profile(profile: str | None) -> str:
    """Normalizes test flags / aliases to a canonical simulation profile."""
    if not profile:
        return SCENARIO_A
    key = profile.strip().lower().replace("-", "_").replace(" ", "_")
    if key in _PROFILE_ALIASES:
        return _PROFILE_ALIASES[key]
    raise ValueError(
        f"Unknown simulation_profile '{profile}'. "
        f"Supported profiles: {SCENARIO_A}, {SCENARIO_B}, {SCENARIO_C}."
    )


def run_simulation_scenario(
    profile: str | None = None,
    *,
    finding_id: str,
    ledger_count: int = 0,
    location: str | None = None,
    action_type: str = "shelf_audit_and_cycle_count",
    instructions: str | None = None,
) -> SimulationOutcome:
    """Executes a deterministic retail simulation scenario for an OperationalTask."""
    canonical = normalize_simulation_profile(profile)
    checked_location = location or "sales_floor_shelf"
    scope_note = f" ({instructions})" if instructions else ""

    if canonical == SCENARIO_A:
        outcome_notes = (
            f"[SIMULATION: {canonical}] Associate verified {ledger_count} units on {checked_location} "
            f"via {action_type}{scope_note}; physical count ({ledger_count}) matches ledger ({ledger_count})."
        )
        return SimulationOutcome(
            is_simulated=True,
            simulation_profile=canonical,
            task_status="completed",
            outcome_code="COMPLETED",
            finding_id=finding_id,
            location_checked=checked_location,
            ledger_count=ledger_count,
            physical_count=ledger_count,
            discrepancy_detected=False,
            barcode_issue_flagged=False,
            outcome_notes=outcome_notes,
            failure_reason=None,
            simulation_summary=outcome_notes,
        )

    if canonical == SCENARIO_B:
        backroom_loc = location or "backroom_staging_rack"
        outcome_notes = (
            f"[SIMULATION: {canonical}] Associate located {ledger_count} units misplaced in {backroom_loc} "
            f"during {action_type}{scope_note}; flagged damaged/unscannable shelf barcode issue for restocking."
        )
        return SimulationOutcome(
            is_simulated=True,
            simulation_profile=canonical,
            task_status="completed",
            outcome_code="COMPLETED",
            finding_id=finding_id,
            location_checked=backroom_loc,
            ledger_count=ledger_count,
            physical_count=ledger_count,
            discrepancy_detected=True,
            barcode_issue_flagged=True,
            outcome_notes=outcome_notes,
            failure_reason=None,
            simulation_summary=outcome_notes,
        )

    # Scenario C: Blocked / Item Missing (phantom stock-out confirmed)
    failure_reason = (
        f"Physical shelf at {checked_location} confirmed empty (0 units found vs {ledger_count} ledger units); "
        f"phantom stock-out confirmed."
    )
    outcome_notes = (
        f"[SIMULATION: {canonical}] Associate completed {action_type}{scope_note} at {checked_location}: "
        f"0 units physically present. Escalated as BLOCKED/FAILED."
    )
    return SimulationOutcome(
        is_simulated=True,
        simulation_profile=canonical,
        task_status="failed",
        outcome_code="BLOCKED",
        finding_id=finding_id,
        location_checked=checked_location,
        ledger_count=ledger_count,
        physical_count=0,
        discrepancy_detected=True,
        barcode_issue_flagged=False,
        outcome_notes=outcome_notes,
        failure_reason=failure_reason,
        simulation_summary=outcome_notes,
    )
