import React, { useEffect, useState } from 'react';
import { Bot, CheckCircle2, XCircle, Play, ShieldAlert, Clock, Activity } from 'lucide-react';
import { apiClient, type AgentRunResponse } from '@/services/apiClient';
import { isBackendFinding } from '@/services/apiAdapters';

interface AgentCommandCenterPanelProps {
  findingId: string;
}

const STAGES = [
  { key: 'investigation_agent', label: 'Investigate' },
  { key: 'decision_agent', label: 'Decide' },
  { key: 'human_approval_gateway', label: 'Approve' },
  { key: 'operations_agent', label: 'Simulate' },
  { key: 'monitoring_agent', label: 'Monitor' },
];

export const AgentCommandCenterPanel: React.FC<AgentCommandCenterPanelProps> = ({ findingId }) => {
  const [run, setRun] = useState<AgentRunResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let mounted = true;
    setRun(null);
    setError(null);
    if (!isBackendFinding(findingId)) return;
    apiClient.listFindingAgentRuns(findingId).then((runs) => {
      if (mounted && runs.length > 0) setRun(runs[0]);
    });
    return () => {
      mounted = false;
    };
  }, [findingId]);

  const handleStart = async () => {
    setLoading(true);
    setError(null);
    try {
      const created = await apiClient.startAgentRun(findingId);
      setRun(created);
    } catch (e: any) {
      setError(e.message || 'Failed to start agent run');
    } finally {
      setLoading(false);
    }
  };

  const handleApproval = async (decision: 'approved' | 'rejected' | 'modified') => {
    if (!run) return;
    setLoading(true);
    setError(null);
    try {
      const updated = await apiClient.submitAgentApproval(
        run.agent_run_id,
        decision,
        'store_manager',
        decision === 'approved'
          ? 'Approved via Agent Command Center'
          : decision === 'modified'
          ? 'Modified to promo_planogram_recheck via Agent Command Center'
          : 'Rejected via Agent Command Center',
        decision === 'modified' ? 'promo_planogram_recheck' : undefined
      );
      setRun(updated);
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
      const runs = await apiClient.listFindingAgentRuns(findingId);
      if (runs.length > 0) setRun(runs[0]);
    } catch (e: any) {
      setError(e.message || 'Failed to update task');
    } finally {
      setLoading(false);
    }
  };

  if (!isBackendFinding(findingId)) return null;

  const activeStageIdx = run
    ? Math.max(0, STAGES.findIndex((s) => s.key === run.current_node))
    : -1;

  return (
    <div className="mt-4 p-4 rounded-xl bg-slate-900/80 border border-cyan-500/30">
      <div className="flex items-center justify-between gap-3 mb-3">
        <div className="flex items-center gap-2">
          <Bot size={16} className="text-cyan-400" />
          <span className="text-sm font-semibold text-white">
            Agent Command Center (2.0 LangGraph)
          </span>
          {run && (
            <span className="text-[10px] font-mono px-2 py-0.5 rounded bg-cyan-950/70 border border-cyan-500/40 text-cyan-300 uppercase">
              {run.status}
            </span>
          )}
        </div>
        <button
          type="button"
          onClick={handleStart}
          disabled={loading}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-cyan-500/20 hover:bg-cyan-500/30 text-cyan-200 border border-cyan-400/40 transition"
        >
          <Play size={12} />
          <span>{loading ? 'Running...' : run ? 'New Agent Run' : 'Trigger Agent Run'}</span>
        </button>
      </div>

      {error && (
        <div className="mb-3 p-2 rounded bg-rose-950/60 border border-rose-500/40 text-xs text-rose-200">
          {error}
        </div>
      )}

      {/* 5-Stage Workflow Indicator */}
      <div className="grid grid-cols-5 gap-1.5 mb-3">
        {STAGES.map((stage, idx) => {
          const isDone = run && (idx < activeStageIdx || run.status === 'completed');
          const isCurrent = run && idx === activeStageIdx && run.status !== 'completed';
          return (
            <div
              key={stage.key}
              className={`text-center py-1.5 px-1 rounded text-[11px] font-mono border ${
                isDone
                  ? 'bg-emerald-950/50 border-emerald-500/40 text-emerald-300'
                  : isCurrent
                  ? 'bg-cyan-950/60 border-cyan-400/60 text-cyan-200'
                  : 'bg-slate-950/50 border-slate-800 text-slate-500'
              }`}
            >
              {stage.label}
            </div>
          );
        })}
      </div>

      {run?.recommendation && (
        <div className="mb-3 p-3 rounded-lg bg-slate-950/70 border border-slate-800 text-xs space-y-1">
          <div className="flex items-center justify-between">
            <span className="font-semibold text-cyan-300">
              Recommendation: {run.recommendation.recommended_action}
            </span>
            <span className="font-mono text-emerald-300">
              Est. Recovery: ₹{run.recommendation.estimated_recovery_inr.toLocaleString()}
            </span>
          </div>
          <p className="text-slate-300">{run.recommendation.rationale}</p>
        </div>
      )}

      {run?.status === 'awaiting_approval' && (
        <div className="mb-3 p-3 rounded-lg bg-amber-950/30 border border-amber-500/40 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2 text-xs text-amber-200">
            <ShieldAlert size={15} className="text-amber-400 shrink-0" />
            <span>Human Approval Gateway: Manager authorization required before simulated dispatch.</span>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={() => handleApproval('approved')}
              disabled={loading}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs font-semibold bg-emerald-600/80 hover:bg-emerald-500 text-white"
            >
              <CheckCircle2 size={13} /> Approve
            </button>
            <button
              type="button"
              onClick={() => handleApproval('modified')}
              disabled={loading}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs font-semibold bg-amber-600/80 hover:bg-amber-500 text-white"
            >
              Modify
            </button>
            <button
              type="button"
              onClick={() => handleApproval('rejected')}
              disabled={loading}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs font-semibold bg-rose-600/80 hover:bg-rose-500 text-white"
            >
              <XCircle size={13} /> Reject
            </button>
          </div>
        </div>
      )}

      {run?.tasks && run.tasks.length > 0 && (
        <div className="mb-3 space-y-1.5">
          {run.tasks.map((t) => (
            <div
              key={t.task_id}
              className="p-2.5 rounded-lg bg-slate-950/70 border border-slate-800 flex items-center justify-between text-xs"
            >
              <div>
                <span className="font-mono text-cyan-300 mr-2">{t.task_id}</span>
                <span className="text-slate-200">{t.simulation_summary}</span>
              </div>
              <div className="flex items-center gap-2 shrink-0">
                <span className="px-2 py-0.5 rounded bg-indigo-950/70 border border-indigo-500/40 text-indigo-300 font-mono text-[10px]">
                  SIMULATED EXECUTION · {t.status.toUpperCase()}
                </span>
                {t.status === 'pending' && (
                  <button
                    type="button"
                    onClick={() => handleTaskStatus(t.task_id, 'completed')}
                    disabled={loading}
                    className="px-2 py-0.5 rounded bg-emerald-700/70 hover:bg-emerald-600 text-white text-[10px] font-semibold"
                  >
                    Complete
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
      )}

      {run?.feedback && run.feedback.length > 0 && (
        <div className="mb-3 p-2.5 rounded-lg bg-emerald-950/20 border border-emerald-500/30 text-[11px] font-mono text-emerald-200 space-y-1">
          <div className="font-semibold text-emerald-300">Resolution Feedback ({run.feedback.length})</div>
          {run.feedback.map((fb) => (
            <div key={fb.feedback_id}>
              Outcome: <span className="uppercase">{fb.outcome}</span> · Units: {fb.recovered_units} · ₹{fb.recovered_revenue_inr.toLocaleString()}
            </div>
          ))}
        </div>
      )}

      {run?.events && run.events.length > 0 && (
        <div className="text-[11px] font-mono text-slate-400 space-y-1 max-h-28 overflow-y-auto">
          <div className="flex items-center gap-1 text-slate-300 font-semibold">
            <Clock size={11} /> Audit Timeline ({run.events.length} events)
          </div>
          {run.events.map((ev) => (
            <div key={ev.event_id} className="flex items-center gap-2">
              <Activity size={10} className="text-cyan-400 shrink-0" />
              <span>
                [{ev.actor}] {ev.event_type}: {ev.state_before || 'init'} → {ev.state_after}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
};
