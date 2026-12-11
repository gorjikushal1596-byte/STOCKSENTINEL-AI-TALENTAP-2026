"""Pydantic schemas for StockSentinel AI 2.0 LangGraph Multi-Agent Orchestration."""

from datetime import datetime
from typing import Any, Literal
from pydantic import BaseModel, Field


AgentRunStatus = Literal[
    "pending",
    "running",
    "awaiting_approval",
    "approved",
    "rejected",
    "completed",
    "needs_review",
    "failed",
]

ApprovalDecision = Literal["approved", "rejected", "modified", "MODIFIED", "APPROVED", "REJECTED"]
TaskStatus = Literal[
    "pending",
    "in_progress",
    "completed",
    "cancelled",
    "failed",
    "blocked",
    "OPEN",
    "IN_PROGRESS",
    "COMPLETED",
    "FAILED",
    "BLOCKED",
    "CANCELLED",
]
ActorRole = Literal["store_manager", "regional_lead", "operations_admin", "store_associate", "system"]


class AgentRunCreateRequest(BaseModel):
    actor: str = Field(default="store_manager", min_length=1, max_length=64)
    actor_role: ActorRole = "store_manager"
    auto_approve: bool = False  # Always defaults to False; human gateway enforces approval
    simulation_profile: str | None = Field(default=None, max_length=64)


class ApprovalRequest(BaseModel):
    decision: ApprovalDecision
    actor: str = Field(..., min_length=1, max_length=64)
    actor_role: Literal["store_manager", "regional_lead", "operations_admin"] = "store_manager"
    modified_action: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=1000)
    manager_notes: str | None = Field(default=None, max_length=1000)
    override_parameters: dict[str, Any] | None = None


class TaskUpdateRequest(BaseModel):
    status: TaskStatus
    actor: str = Field(..., min_length=1, max_length=64)
    actor_role: ActorRole = "store_associate"
    notes: str | None = Field(default=None, max_length=1000)
    recovered_units: int | None = Field(default=None, ge=0)
    simulation_profile: str | None = Field(default=None, max_length=64)
    outcome_notes: str | None = Field(default=None, max_length=1000)
    failure_reason: str | None = Field(default=None, max_length=1000)


class InvestigationReportSchema(BaseModel):
    report_id: str
    agent_run_id: str
    finding_id: str
    root_cause_hypothesis: str
    evidence_summary: dict[str, Any] = Field(default_factory=dict)
    confidence: float
    sufficient_evidence: bool
    retrieval_attempts: int
    created_at: datetime


class RecommendationSchema(BaseModel):
    recommendation_id: str
    agent_run_id: str
    finding_id: str
    recommended_action: str
    rationale: str
    estimated_recovery_inr: float
    priority_score: float
    requires_human_approval: bool
    created_at: datetime


class OperationalTaskSchema(BaseModel):
    task_id: str
    agent_run_id: str
    finding_id: str
    action_type: str
    assigned_role: str
    status: TaskStatus
    instructions: str | None = None
    location: str | None = None
    is_simulated: bool = True
    simulation_profile: str = "default"
    outcome_notes: str | None = None
    failure_reason: str | None = None
    simulation_summary: str | None = None
    created_at: datetime
    updated_at: datetime


class ApprovalSchema(BaseModel):
    approval_id: str
    agent_run_id: str
    finding_id: str
    decision: str
    actor: str
    actor_role: str
    notes: str | None = None
    manager_notes: str | None = None
    override_parameters: dict[str, Any] = Field(default_factory=dict)
    decided_at: datetime | None = None
    created_at: datetime


class ExecutionEventSchema(BaseModel):
    event_id: str
    finding_id: str
    agent_run_id: str
    task_id: str | None = None
    approval_id: str | None = None
    actor: str
    event_type: str
    state_before: str | None = None
    state_after: str | None = None
    tool_input_summary: str | None = None
    tool_result_summary: str | None = None
    failure_reason: str | None = None
    timestamp: datetime


class ResolutionFeedbackSchema(BaseModel):
    feedback_id: str
    agent_run_id: str
    finding_id: str
    task_id: str | None = None
    outcome: str
    recovered_units: int
    recovered_revenue_inr: float
    actor: str
    notes: str | None = None
    created_at: datetime


class AgentRunResponse(BaseModel):
    agent_run_id: str
    finding_id: str
    status: str
    current_node: str
    actor: str
    failure_reason: str | None = None
    created_at: datetime
    updated_at: datetime
    investigation_report: InvestigationReportSchema | None = None
    recommendation: RecommendationSchema | None = None
    approval: ApprovalSchema | None = None
    tasks: list[OperationalTaskSchema] = Field(default_factory=list)
    events: list[ExecutionEventSchema] = Field(default_factory=list)
    feedback: list[ResolutionFeedbackSchema] = Field(default_factory=list)
