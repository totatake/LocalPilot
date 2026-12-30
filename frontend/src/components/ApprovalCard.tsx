import { useState } from "react";
import { AlertTriangle, Check, FileEdit, Terminal, X } from "lucide-react";
import type { ApprovalRecord } from "../types";
import { DiffViewer } from "./DiffViewer";

interface ApprovalCardProps {
  approval: ApprovalRecord;
  busy: boolean;
  onDecision: (decision: "approve" | "reject", reason?: string) => Promise<void>;
}

export function ApprovalCard({ approval, busy, onDecision }: ApprovalCardProps) {
  const [reason, setReason] = useState("");
  const isEdit = approval.tool_name === "edit_file";
  const preview = approval.preview;

  return (
    <section className="approval-card" aria-label="Approval required">
      <div className="approval-header">
        <div className="approval-title">
          {isEdit ? <FileEdit size={17} /> : <Terminal size={17} />}
          <span>
            {isEdit ? "ファイル編集の承認" : "コマンド実行の承認"}
          </span>
        </div>
        <span className="approval-badge">
          {isEdit
            ? preview.is_new_file
              ? "NEW FILE"
              : `+${preview.additions ?? 0} / -${preview.deletions ?? 0}`
            : preview.background
            ? "BACKGROUND SERVER"
            : "SHELL"}
        </span>
      </div>

      {isEdit ? (
        <div className="approval-body">
          <div className="approval-path">{preview.path ?? ""}</div>
          <div className="approval-diff-wrap">
            <DiffViewer
              diff={preview.diff ?? "(diff empty)"}
              filePath={preview.path}
              wrapLines={false}
            />
          </div>
          <p className="approval-note">
            承認すると、編集直前にGit自動チェックポイントを作成します。
          </p>
        </div>
      ) : (
        <div className="approval-body">
          <div className="approval-meta">
            workdir: <code>{preview.workdir ?? "."}</code>
            {preview.background ? (
              <> / <strong>バックグラウンド起動</strong></>
            ) : (
              <> / timeout: <code>{preview.timeout_sec ?? 60}s</code></>
            )}
          </div>
          <pre className="command-preview">{preview.command ?? ""}</pre>
          {preview.warnings && preview.warnings.length > 0 && (
            <div className="warning-box">
              <AlertTriangle size={15} />
              <ul>
                {preview.warnings.map((w, idx) => (
                  <li key={idx}>{w}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      <input
        type="text"
        className="reject-reason-input"
        placeholder="差し戻し理由（Reject時・任意）"
        value={reason}
        onChange={(e) => setReason(e.target.value)}
        disabled={busy}
      />

      <div className="approval-actions">
        <button
          type="button"
          className="btn btn-reject"
          disabled={busy}
          onClick={() => onDecision("reject", reason)}
        >
          <X size={17} />
          <span>Reject</span>
        </button>
        <button
          type="button"
          className="btn btn-approve"
          disabled={busy}
          onClick={() => onDecision("approve")}
        >
          <Check size={17} />
          <span>Approve</span>
        </button>
      </div>
    </section>
  );
}
