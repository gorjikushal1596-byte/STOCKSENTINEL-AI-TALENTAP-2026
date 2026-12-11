import React, { useEffect, useState } from 'react';
import {
  Bot,
  CheckCircle2,
  XCircle,
  Play,
  ShieldAlert,
  Clock,
  Activity,
  SlidersHorizontal,
  ArrowRight,
  Sparkles,
} from 'lucide-react';
import { apiClient, type AgentRunResponse } from '@/services/apiClient';
import { isBackendFinding } from '@/services/apiAdapters';

interface AgentCommandCenterPanelProps {
  findingId: string;
  onRunUpdated?: (findingId: string, status: string) => void;
  onTaskCompleted?: (findingId: string) => void;
}

const STRATEGY_OPTIONS = [
  { value: 'shelf_audit_and_cycle_count', label: 'Shelf Audit & Cycle Count' },
  { value: 'promo_planogram_recheck', label: 'Promo & Planogram Recheck' },
  { value: 'pos_rescan_check', label: 'POS & Barcode Rescan Check' },
];

const ROLE_LABELS: Record<string, string> = {
  store_associate: 'Store Associate',
  inventory_manager: 'Inventory Manager',
  store_manager: 'Store Manager',
  regional_lead: 'Regional Lead',
  operations_admin: 'Retail Operations Manager',
  investigation_agent: 'Investigation Agent',
  decision_agent: 'Decision Agent',
  operations_agent: 'Operations Agent',
  monitoring_agent: 'Monitoring Agent',
};

const ACTION_LABELS: Record<string, string> = {
  shelf_audit_and_cycle_count: 'Shelf Audit & Cycle Count',
  promo_planogram_recheck: 'Promo & Planogram Recheck',
  pos_rescan_check: 'POS & Barcode Rescan Check',
};

const OUTCOME_LABELS: Record<string, string> = {
  resolved_phantom: 'Phantom Stock-Out Resolved',
  stock_restored: 'Stock Restored',
  rejected_by_human: 'Rejected by Store Manager',
  needs_review: 'Needs Manual Review',
  unresolved: 'Unresolved / Blocked',
};

const humanize = (val: string | null | undefined, map?: Record<string, string>): string => {
  if (!val) return '';
  if (map && map[val]) return map[val];
  return val.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
};

const STAGES = [
  { key: 'investigation_agent', num: '01', label: 'Investigate' },
  { key: 'decision_agent', num: '02', label: 'Decide' },
  { key: 'human_approval_gateway', num: '03', label: 'Approve' },
  { key: 'operations_agent', num: '04', label: 'Simulate' },
  { key: 'monitoring_agent', num: '05', label: 'Monitor' },
];

export const AgentCommandCenterPanel: React.FC<AgentCommandCenterPanelProps> = ({
  findingId,
  onRunUpdated,
  onTaskCompleted,
}) => {
  const [run, setRun] = useState<AgentRunResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showModifyForm, setShowModifyForm] = useState(false);
  const [modifiedAction, setModifiedAction] = useState('promo_planogram_recheck');
  const [modifyNotes, setModifyNotes] = useState('');

  useEffect(() => {
    let mounted = true;
    setRun(null);
    setError(null);
    setShowModifyForm(false);
    if (!isBackendFinding(findingId)) return;
    apiClient.listFindingAgentRuns(findingId).then((runs) => {
      if (mounted && runs.length > 0) {
        setRun(runs[0]);
        onRunUpdated?.(findingId, runs[0].status);
      }
    });
    return () => {
      mounted = false;
    };
  }, [findingId]);

  const handleStart = async () => {
    setLoading(true);
    setError(null);
    setShowModifyForm(false);
    try {
      const created = await apiClient.startAgentRun(findingId);
      setRun(created);
      onRunUpdated?.(findingId, created.status);
    } catch (e: any) {
      setError(e.message || 'Failed to start agent run');
    } finally {
      setLoading(false);
    }
  };

  const handleApproval = async (
    decision: 'approved' | 'rejected' | 'modified',
    customAction?: string,
    customNotes?: string
  ) => {
    if (!run) return;
    setLoading(true);
    setError(null);
    try {
      const updated = await apiClient.submitAgentApproval(
        run.agent_run_id,
        decision,
        'store_manager',
        customNotes ||
          (decision === 'approved'
            ? 'Approved via Agent Command Center'
            : decision === 'modified'
            ? `Modified to ${customAction || modifiedAction} via Agent Command Center`
            : 'Rejected via Agent Command Center'),
        decision === 'modified' ? customAction || modifiedAction : undefined
      );
      setRun(updated);
      setShowModifyForm(false);
      onRunUpdated?.(findingId, updated.status);
    } catch (e: any) {
      setError(e.message || 'Failed to submit approval');
    } finally {
      setLoading(false);
    }
  };

  const handleTaskStatus = async (taskId: string, status: 'completed' | 'failed') => {
    if (!run) return;
    setLoading(true);
    setError(null);
    try {
      await apiClient.updateAgentTaskStatus(
        taskId,
        status,
        'store_associate',
        status === 'completed' ? 5 : undefined
      );
      if (status === 'completed') {
        await apiClient.updateFindingStatus(findingId, 'verified');
        onTaskCompleted?.(findingId);
      }
      const runs = await apiClient.listFindingAgentRuns(findingId);
      if (runs.length > 0) {
        setRun(runs[0]);
        onRunUpdated?.(findingId, runs[0].status);
      }
    } catch (e: any) {
      setError(e.message || 'Failed to update task');
    } finally {
      setLoading(false);
    }
  };

  if (!isBackendFinding(findingId)) return null;

  const activeStageIdx = run
    ? run.status === 'awaiting_approval'
      ? 2
      : Math.max(0, STAGES.findIndex((s) => s.key === run.current_node))
    : -1;

  const statusTone =
    run?.status === 'completed'
      ? 'done'
      : run?.status === 'rejected' || run?.status === 'failed'
      ? 'danger'
      : run?.status === 'awaiting_approval'
      ? 'warn'
      : 'active';

  return (
    <div className="acc-panel">
      {/* Header */}
      <div className="acc-header">
        <div className="acc-title-group">
          <Bot size={16} className="acc-icon-cyan" />
          <span className="acc-title">Agent Command Center</span>
          <span className="acc-version-pill">2.0 LANGGRAPH</span>
          {run && (
            <span className={`acc-status-badge ${statusTone}`}>
              {run.status.replace('_', ' ')}
            </span>
          )}
        </div>
        <button
          type="button"
          onClick={handleStart}
          disabled={loading}
          className="acc-btn acc-btn-trigger"
        >
          <Play size={12} />
          <span>{loading ? 'Running...' : run ? 'New Agent Run' : 'Run Agent Workflow'}</span>
        </button>
      </div>

      {error && <div className="acc-error-box">{error}</div>}

      {/* 5-Step Workflow Stepper */}
      <div className="acc-stepper">
        {STAGES.map((stage, idx) => {
          const isCompleted =
            run &&
            (run.status === 'completed' ||
              idx < activeStageIdx ||
              (run.status === 'rejected' && idx <= 2));
          const isCurrent =
            run &&
            run.status !== 'completed' &&
            run.status !== 'rejected' &&
            idx === activeStageIdx;
          const isRejectedStep = run?.status === 'rejected' && idx === 2;

          const stepClass = isRejectedStep
            ? 'rejected'
            : isCompleted
            ? 'done'
            : isCurrent
            ? 'current'
            : 'idle';

          return (
            <React.Fragment key={stage.key}>
              <div className={`acc-step ${stepClass} ${loading && idx <= 2 ? 'pulsing' : ''}`}>
                <span className="acc-step-num">{stage.num}</span>
                <span className="acc-step-label">{stage.label}</span>
              </div>
              {idx < STAGES.length - 1 && (
                <ArrowRight size={12} className="acc-step-arrow" />
              )}
            </React.Fragment>
          );
        })}
      </div>

      {/* Investigation Hypothesis */}
      {run?.investigation_report && (
        <div className="acc-card">
          <div className="acc-card-head">
            <span className="acc-card-label">
              <Sparkles size={12} /> Investigation Hypothesis
            </span>
            <span className="acc-mono-accent">
              Confidence: {run.investigation_report.confidence.toFixed(1)}%
            </span>
          </div>
          <p className="acc-card-body">{run.investigation_report.root_cause_hypothesis}</p>
        </div>
      )}

      {/* Decision Recommendation */}
      {run?.recommendation && (
        <div className="acc-card">
          <div className="acc-card-head">
            <span className="acc-card-label">
              {showModifyForm && run.status === 'awaiting_approval'
                ? 'Override Preview:'
                : 'Recommendation:'}{' '}
              <code>
                {humanize(
                  showModifyForm && run.status === 'awaiting_approval'
                    ? modifiedAction
                    : run.recommendation.recommended_action,
                  ACTION_LABELS
                )}
              </code>
            </span>
            <span className="acc-recovery-val">
              Est. Recovery: ₹{run.recommendation.estimated_recovery_inr.toLocaleString()}
            </span>
          </div>
          <p className="acc-card-body">{run.recommendation.rationale}</p>
        </div>
      )}

      {/* Human Approval Gateway */}
      {run?.status === 'awaiting_approval' && (
        <div className="acc-gateway-box">
          <div className="acc-gateway-msg">
            <ShieldAlert size={16} className="acc-icon-amber" />
            <span>
              <strong>Human Approval Gateway:</strong> Manager authorization required before simulated dispatch.
            </span>
          </div>
          <div className="acc-gateway-actions">
            <button
              type="button"
              onClick={() => handleApproval('approved')}
              disabled={loading}
              className="acc-btn acc-btn-approve"
            >
              <CheckCircle2 size={13} /> Approve
            </button>
            <button
              type="button"
              onClick={() => setShowModifyForm((prev) => !prev)}
              disabled={loading}
              className="acc-btn acc-btn-modify"
            >
              <SlidersHorizontal size={13} /> Modify
            </button>
            <button
              type="button"
              onClick={() => handleApproval('rejected')}
              disabled={loading}
              className="acc-btn acc-btn-reject"
            >
              <XCircle size={13} /> Reject
            </button>
          </div>
        </div>
      )}

      {/* Interactive Modify Form */}
      {run?.status === 'awaiting_approval' && showModifyForm && (
        <div className="acc-modify-drawer">
          <div className="acc-modify-fields">
            <select
              value={modifiedAction}
              onChange={(e) => setModifiedAction(e.target.value)}
              className="acc-input"
              aria-label="Modified Action Strategy"
            >
              {STRATEGY_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
            <input
              type="text"
              value={modifyNotes}
              onChange={(e) => setModifyNotes(e.target.value)}
              placeholder="Optional manager override note..."
              className="acc-input"
            />
          </div>
          <div className="acc-modify-actions">
            <button
              type="button"
              onClick={() => handleApproval('modified', modifiedAction, modifyNotes)}
              disabled={loading}
              className="acc-btn acc-btn-modify"
            >
              Confirm Override
            </button>
            <button
              type="button"
              onClick={() => setShowModifyForm(false)}
              disabled={loading}
              className="acc-btn acc-btn-cancel"
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {/* Simulated Operational Tasks */}
      {run?.tasks && run.tasks.length > 0 && (
        <div className="acc-tasks-list">
          {run.tasks.map((t) => (
            <div key={t.task_id} className="acc-task-row">
              <div className="acc-task-info">
                <span className="acc-task-id">
                  Assigned to: {humanize(t.assigned_role, ROLE_LABELS)}
                </span>
                <span className="acc-task-summary">
                  {humanize(t.action_type, ACTION_LABELS)} · Sales Floor (No ERP ledger mutation)
                </span>
              </div>
              <div className="acc-task-actions">
                <span className="acc-sim-badge">
                  SIMULATED EXECUTION · {t.status.toUpperCase()}
                </span>
                {t.status === 'pending' && (
                  <button
                    type="button"
                    onClick={() => handleTaskStatus(t.task_id, 'completed')}
                    disabled={loading}
                    className="acc-btn acc-btn-complete"
                  >
                    Complete
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
      )}

      {/* Resolution Feedback */}
      {run?.feedback && run.feedback.length > 0 && (
        <div className="acc-feedback-box">
          <div className="acc-feedback-title">
            Resolution Summary ({run.feedback.length})
          </div>
          {run.feedback.map((fb) => (
            <div key={fb.feedback_id} className="acc-feedback-row">
              Outcome: <strong>{humanize(fb.outcome, OUTCOME_LABELS)}</strong> · Recovered Units: {fb.recovered_units} · ₹
              {fb.recovered_revenue_inr.toLocaleString()}
            </div>
          ))}
        </div>
      )}

      {/* Audit Timeline */}
      {run?.events && run.events.length > 0 && (
        <div className="acc-timeline">
          <div className="acc-timeline-head">
            <Clock size={12} /> Audit Timeline ({run.events.length} events)
          </div>
          <div className="acc-timeline-items">
            {run.events.map((ev) => (
              <div key={ev.event_id} className="acc-timeline-row">
                <Activity size={11} className="acc-icon-cyan" />
                <span>
                  [{humanize(ev.actor, ROLE_LABELS)}] {humanize(ev.event_type)}:{' '}
                  {humanize(ev.state_before || 'init')} → {humanize(ev.state_after)}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Interactive Modify Form */}
      {run?.status === 'awaiting_approval' && showModifyForm && (
        <div className="acc-modify-drawer">
          <div className="acc-modify-fields">
            <select
              value={modifiedAction}
              onChange={(e) => setModifiedAction(e.target.value)}
              className="acc-input"
              aria-label="Modified Action Strategy"
            >
              {STRATEGY_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
            <input
              type="text"
              value={modifyNotes}
              onChange={(e) => setModifyNotes(e.target.value)}
              placeholder="Optional manager override note..."
              className="acc-input"
            />
          </div>
          <div className="acc-modify-actions">
            <button
              type="button"
              onClick={() => handleApproval('modified', modifiedAction, modifyNotes)}
              disabled={loading}
              className="acc-btn acc-btn-modify"
            >
              Confirm Override
            </button>
            <button
              type="button"
              onClick={() => setShowModifyForm(false)}
              disabled={loading}
              className="acc-btn acc-btn-cancel"
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      <style>{`
        .acc-panel {
          margin-top: 14px;
          padding: 16px;
          border-radius: 12px;
          background: rgba(10, 20, 38, 0.85);
          border: 1px solid rgba(0, 242, 254, 0.28);
          display: flex;
          flex-direction: column;
          gap: 12px;
          box-shadow: 0 10px 30px -10px rgba(0, 0, 0, 0.65);
        }

        .acc-header {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 10px;
          flex-wrap: wrap;
        }

        .acc-title-group {
          display: flex;
          align-items: center;
          gap: 8px;
          flex-wrap: wrap;
        }

        .acc-icon-cyan {
          color: var(--cyan-primary, #00f2fe);
          flex-shrink: 0;
        }

        .acc-icon-amber {
          color: #fbbf24;
          flex-shrink: 0;
        }

        .acc-title {
          font-family: var(--font-display, 'Outfit', sans-serif);
          font-size: 0.92rem;
          font-weight: 700;
          color: #ffffff;
        }

        .acc-version-pill {
          font-family: var(--font-mono, monospace);
          font-size: 0.62rem;
          font-weight: 700;
          padding: 2px 7px;
          border-radius: 999px;
          background: rgba(0, 242, 254, 0.12);
          border: 1px solid rgba(0, 242, 254, 0.35);
          color: #67e8f9;
        }

        .acc-status-badge {
          font-family: var(--font-mono, monospace);
          font-size: 0.65rem;
          font-weight: 700;
          padding: 2px 8px;
          border-radius: 999px;
          text-transform: uppercase;
        }
        .acc-status-badge.active {
          background: rgba(56, 189, 248, 0.15);
          border: 1px solid rgba(56, 189, 248, 0.45);
          color: #7dd3fc;
        }
        .acc-status-badge.warn {
          background: rgba(245, 158, 11, 0.15);
          border: 1px solid rgba(245, 158, 11, 0.5);
          color: #fcd34d;
        }
        .acc-status-badge.done {
          background: rgba(16, 185, 129, 0.15);
          border: 1px solid rgba(16, 185, 129, 0.45);
          color: #6ee7b7;
        }
        .acc-status-badge.danger {
          background: rgba(239, 68, 68, 0.15);
          border: 1px solid rgba(239, 68, 68, 0.45);
          color: #fca5a5;
        }

        .acc-btn {
          display: inline-flex;
          align-items: center;
          gap: 6px;
          padding: 6px 12px;
          border-radius: 8px;
          font-size: 0.74rem;
          font-weight: 600;
          cursor: pointer;
          border: 1px solid transparent;
          transition: all 0.18s ease;
        }
        .acc-btn:disabled {
          opacity: 0.55;
          cursor: not-allowed;
        }

        .acc-btn-trigger {
          background: linear-gradient(135deg, rgba(0, 242, 254, 0.22), rgba(37, 99, 235, 0.28));
          border-color: rgba(0, 242, 254, 0.5);
          color: #e0f2fe;
        }
        .acc-btn-trigger:hover:not(:disabled) {
          background: linear-gradient(135deg, rgba(0, 242, 254, 0.34), rgba(37, 99, 235, 0.42));
          box-shadow: 0 0 14px rgba(0, 242, 254, 0.28);
        }

        .acc-btn-approve {
          background: rgba(16, 185, 129, 0.22);
          border-color: rgba(16, 185, 129, 0.55);
          color: #a7f3d0;
        }
        .acc-btn-approve:hover:not(:disabled) {
          background: rgba(16, 185, 129, 0.36);
        }

        .acc-btn-modify {
          background: rgba(245, 158, 11, 0.22);
          border-color: rgba(245, 158, 11, 0.55);
          color: #fde68a;
        }
        .acc-btn-modify:hover:not(:disabled) {
          background: rgba(245, 158, 11, 0.36);
        }

        .acc-btn-reject {
          background: rgba(239, 68, 68, 0.22);
          border-color: rgba(239, 68, 68, 0.55);
          color: #fecaca;
        }
        .acc-btn-reject:hover:not(:disabled) {
          background: rgba(239, 68, 68, 0.36);
        }

        .acc-btn-complete {
          background: rgba(16, 185, 129, 0.25);
          border-color: rgba(16, 185, 129, 0.55);
          color: #a7f3d0;
          padding: 3px 9px;
          font-size: 0.68rem;
        }

        .acc-error-box {
          padding: 8px 10px;
          border-radius: 8px;
          background: rgba(239, 68, 68, 0.14);
          border: 1px solid rgba(239, 68, 68, 0.45);
          color: #fca5a5;
          font-size: 0.74rem;
        }

        .acc-stepper {
          display: flex;
          align-items: center;
          gap: 6px;
          flex-wrap: wrap;
          padding: 10px;
          border-radius: 10px;
          background: rgba(3, 7, 18, 0.65);
          border: 1px solid rgba(255, 255, 255, 0.06);
        }

        .acc-step {
          flex: 1;
          min-width: 72px;
          display: flex;
          flex-direction: column;
          align-items: center;
          gap: 2px;
          padding: 6px 8px;
          border-radius: 8px;
          font-family: var(--font-mono, monospace);
          border: 1px solid rgba(255, 255, 255, 0.08);
          background: rgba(15, 23, 42, 0.6);
          color: #64748b;
        }
        .acc-step.done {
          background: rgba(16, 185, 129, 0.14);
          border-color: rgba(16, 185, 129, 0.45);
          color: #6ee7b7;
        }
        .acc-step.current {
          background: rgba(0, 242, 254, 0.15);
          border-color: rgba(0, 242, 254, 0.65);
          color: #e0f2fe;
          box-shadow: 0 0 12px rgba(0, 242, 254, 0.22);
        }
        .acc-step.rejected {
          background: rgba(239, 68, 68, 0.16);
          border-color: rgba(239, 68, 68, 0.55);
          color: #fca5a5;
        }
        .acc-step.pulsing {
          animation: accPulse 1.1s ease-in-out infinite;
          border-color: rgba(0, 242, 254, 0.7);
          color: #e0f2fe;
        }
        @keyframes accPulse {
          0%, 100% { box-shadow: 0 0 4px rgba(0, 242, 254, 0.15); }
          50% { box-shadow: 0 0 14px rgba(0, 242, 254, 0.45); }
        }

        .acc-modify-drawer {
          padding: 10px 12px;
          border-radius: 8px;
          background: rgba(15, 23, 42, 0.9);
          border: 1px solid rgba(245, 158, 11, 0.45);
          display: flex;
          flex-direction: column;
          gap: 8px;
        }
        .acc-modify-fields {
          display: grid;
          grid-template-columns: 1fr 1fr;
          gap: 8px;
        }
        .acc-input {
          padding: 6px 8px;
          border-radius: 6px;
          background: rgba(3, 7, 18, 0.85);
          border: 1px solid rgba(56, 189, 248, 0.3);
          color: #f1f5f9;
          font-size: 0.72rem;
        }
        .acc-modify-actions {
          display: flex;
          justify-content: flex-end;
          gap: 8px;
        }
        .acc-btn-cancel {
          background: rgba(100, 116, 139, 0.2);
          border-color: rgba(148, 163, 184, 0.35);
          color: #cbd5e1;
        }

        .acc-step-num {
          font-size: 0.6rem;
          opacity: 0.75;
        }
        .acc-step-label {
          font-size: 0.72rem;
          font-weight: 700;
        }
        .acc-step-arrow {
          color: #475569;
          flex-shrink: 0;
        }

        .acc-card {
          padding: 10px 12px;
          border-radius: 8px;
          background: rgba(3, 7, 18, 0.65);
          border: 1px solid rgba(56, 189, 248, 0.18);
          display: flex;
          flex-direction: column;
          gap: 5px;
        }

        .acc-card-head {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 8px;
          flex-wrap: wrap;
        }

        .acc-card-label {
          display: inline-flex;
          align-items: center;
          gap: 5px;
          font-size: 0.75rem;
          font-weight: 700;
          color: #7dd3fc;
        }
        .acc-card-label code {
          font-family: var(--font-mono, monospace);
          color: #00f2fe;
          background: rgba(0, 242, 254, 0.1);
          padding: 1px 6px;
          border-radius: 4px;
        }

        .acc-mono-accent {
          font-family: var(--font-mono, monospace);
          font-size: 0.72rem;
          color: #38bdf8;
        }

        .acc-recovery-val {
          font-family: var(--font-mono, monospace);
          font-size: 0.75rem;
          font-weight: 700;
          color: #34d399;
        }

        .acc-card-body {
          font-size: 0.76rem;
          line-height: 1.45;
          color: #cbd5e1;
        }

        .acc-gateway-box {
          padding: 12px;
          border-radius: 10px;
          background: rgba(245, 158, 11, 0.1);
          border: 1px solid rgba(245, 158, 11, 0.45);
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 10px;
          flex-wrap: wrap;
        }

        .acc-gateway-msg {
          display: flex;
          align-items: center;
          gap: 8px;
          font-size: 0.75rem;
          color: #fde68a;
        }

        .acc-gateway-actions {
          display: flex;
          align-items: center;
          gap: 8px;
          flex-wrap: wrap;
        }

        .acc-tasks-list {
          display: flex;
          flex-direction: column;
          gap: 6px;
        }

        .acc-task-row {
          padding: 9px 11px;
          border-radius: 8px;
          background: rgba(3, 7, 18, 0.7);
          border: 1px solid rgba(99, 102, 241, 0.3);
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 10px;
          flex-wrap: wrap;
        }

        .acc-task-info {
          display: flex;
          align-items: center;
          gap: 8px;
          font-size: 0.74rem;
          color: #e2e8f0;
        }

        .acc-task-id {
          font-family: var(--font-mono, monospace);
          color: #38bdf8;
          font-weight: 700;
        }

        .acc-task-actions {
          display: flex;
          align-items: center;
          gap: 8px;
        }

        .acc-sim-badge {
          font-family: var(--font-mono, monospace);
          font-size: 0.64rem;
          font-weight: 700;
          padding: 2px 8px;
          border-radius: 999px;
          background: rgba(99, 102, 241, 0.18);
          border: 1px solid rgba(129, 140, 248, 0.45);
          color: #c7d2fe;
        }

        .acc-feedback-box {
          padding: 9px 11px;
          border-radius: 8px;
          background: rgba(16, 185, 129, 0.1);
          border: 1px solid rgba(16, 185, 129, 0.35);
          font-family: var(--font-mono, monospace);
          font-size: 0.71rem;
          color: #a7f3d0;
          display: flex;
          flex-direction: column;
          gap: 3px;
        }

        .acc-feedback-title {
          font-weight: 700;
          color: #6ee7b7;
        }

        .acc-timeline {
          padding: 9px 11px;
          border-radius: 8px;
          background: rgba(3, 7, 18, 0.6);
          border: 1px solid rgba(255, 255, 255, 0.06);
          display: flex;
          flex-direction: column;
          gap: 6px;
        }

        .acc-timeline-head {
          display: flex;
          align-items: center;
          gap: 6px;
          font-family: var(--font-mono, monospace);
          font-size: 0.7rem;
          font-weight: 700;
          color: #94a3b8;
        }

        .acc-timeline-items {
          display: flex;
          flex-direction: column;
          gap: 4px;
          max-height: 120px;
          overflow-y: auto;
        }

        .acc-timeline-row {
          display: flex;
          align-items: center;
          gap: 6px;
          font-family: var(--font-mono, monospace);
          font-size: 0.68rem;
          color: #94a3b8;
        }
      `}</style>
    </div>
  );
};
