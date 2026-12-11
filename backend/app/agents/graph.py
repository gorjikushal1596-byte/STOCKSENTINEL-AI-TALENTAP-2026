"""StockSentinel AI 2.0 — LangGraph StateGraph Orchestration.

Graph Flow:
  investigation_agent
    ├─ (insufficient evidence & attempts < 2) -> investigation_agent (bounded retry)
    ├─ (insufficient evidence & attempts >= 2) -> monitoring_agent (needs_review) -> END
    └─ (sufficient evidence) -> decision_agent -> [INTERRUPT: human_approval_gateway]
         ├─ (rejected) -> monitoring_agent (recorded rejection) -> END
         └─ (approved) -> operations_agent -> monitoring_agent -> END
"""

import sqlite3
from functools import partial
from pathlib import Path
from sqlalchemy.orm import Session
from langgraph.graph import StateGraph, END
from langgraph.checkpoint.sqlite import SqliteSaver

from app.agents.state import StockSentinelGraphState
from app.agents.investigation_agent import investigation_agent_node
from app.agents.decision_agent import decision_agent_node
from app.agents.human_gateway import human_approval_gateway_node
from app.agents.operations_agent import operations_agent_node
from app.agents.monitoring_agent import monitoring_agent_node


_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_CHECKPOINT_DB = _PROJECT_ROOT / "stocksentinel_checkpoints.db"
_CONN = sqlite3.connect(str(_CHECKPOINT_DB), check_same_thread=False)
_CHECKPOINTER = SqliteSaver(_CONN)


def _route_after_investigation(state: StockSentinelGraphState) -> str:
    if state.get("sufficient_evidence"):
        return "decision_agent"
    if int(state.get("retrieval_attempts", 0)) < 2:
        return "investigation_agent"
    return "monitoring_agent"


def _route_after_gateway(state: StockSentinelGraphState) -> str:
    decision = (state.get("approval_decision") or "").strip().lower()
    if decision in ("approved", "modified"):
        return "operations_agent"
    if decision == "rejected":
        return "monitoring_agent"
    return END


def build_stocksentinel_graph(db: Session):
    """Compiles the StockSentinel 2.0 LangGraph with Human Approval Gateway interrupt."""
    workflow = StateGraph(StockSentinelGraphState)

    workflow.add_node("investigation_agent", partial(investigation_agent_node, db=db))
    workflow.add_node("decision_agent", partial(decision_agent_node, db=db))
    workflow.add_node("human_approval_gateway", partial(human_approval_gateway_node, db=db))
    workflow.add_node("operations_agent", partial(operations_agent_node, db=db))
    workflow.add_node("monitoring_agent", partial(monitoring_agent_node, db=db))

    workflow.set_entry_point("investigation_agent")

    workflow.add_conditional_edges(
        "investigation_agent",
        _route_after_investigation,
        {
            "investigation_agent": "investigation_agent",
            "decision_agent": "decision_agent",
            "monitoring_agent": "monitoring_agent",
        },
    )

    workflow.add_edge("decision_agent", "human_approval_gateway")

    workflow.add_conditional_edges(
        "human_approval_gateway",
        _route_after_gateway,
        {
            "operations_agent": "operations_agent",
            "monitoring_agent": "monitoring_agent",
            END: END,
        },
    )

    workflow.add_edge("operations_agent", "monitoring_agent")
    workflow.add_edge("monitoring_agent", END)

    return workflow.compile(
        checkpointer=_CHECKPOINTER,
        interrupt_before=["human_approval_gateway"],
    )
