import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { CheckCircle2 } from "lucide-react";
import type { SessionState } from "../types";

interface PlanTabProps {
  planMarkdown: string;
  planVersion: number;
  state: SessionState;
  busy: boolean;
  onApprovePlan: () => Promise<void>;
}

export function PlanTab({
  planMarkdown,
  planVersion,
  state,
  busy,
  onApprovePlan,
}: PlanTabProps) {
  const canApprove =
    state === "WAITING_PLAN_APPROVAL" && planMarkdown.trim().length > 0;

  return (
    <div className="panel-layout">
      <div className="panel-header">
        <span className="panel-title">implementation_plan.md</span>
        {planVersion > 0 && <span className="meta-pill">v{planVersion}</span>}
      </div>

      <div className="panel-scroll">
        {planMarkdown.trim() ? (
          <div className="markdown-body plan-body">
            <ReactMarkdown remarkPlugins={[remarkGfm]}>
              {planMarkdown}
            </ReactMarkdown>
          </div>
        ) : (
          <div className="empty-state">
            <p className="empty-title">計画書はまだありません</p>
            <p className="empty-desc">
              Chatタブから依頼を送信すると、エージェントが調査を行いここに
              implementation_plan.md を生成します。
            </p>
          </div>
        )}
      </div>

      <div className="sticky-footer">
        <button
          type="button"
          className="btn btn-primary full-width"
          disabled={!canApprove || busy}
          onClick={() => void onApprovePlan()}
        >
          <CheckCircle2 size={18} />
          <span>
            {canApprove
              ? "計画を承認して実装開始"
              : state === "EXECUTING" || state === "WAITING_TOOL_APPROVAL"
              ? "実装を実行中"
              : state === "COMPLETED"
              ? "実装完了"
              : "計画の作成待ち"}
          </span>
        </button>
      </div>
    </div>
  );
}
