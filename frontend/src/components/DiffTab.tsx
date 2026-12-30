import { useState } from "react";
import { ChevronDown, ChevronRight, RefreshCw, RotateCcw } from "lucide-react";
import type { DiffResponse, SessionState } from "../types";
import { DiffLines } from "./ApprovalCard";

interface DiffTabProps {
  diff: DiffResponse | null;
  state: SessionState;
  loading: boolean;
  busy: boolean;
  onRefresh: () => Promise<void>;
  onRollback: (checkpointId: string) => Promise<void>;
}

export function DiffTab({
  diff,
  state,
  loading,
  busy,
  onRefresh,
  onRollback,
}: DiffTabProps) {
  const [confirmCpId, setConfirmCpId] = useState<string | null>(null);
  const [showHistory, setShowHistory] = useState(false);

  const latestCheckpoint = diff?.checkpoints?.[0] ?? null;
  const rollbackBlocked = state === "EXECUTING" || busy;

  const handleConfirmRollback = async (cpId: string) => {
    setConfirmCpId(null);
    await onRollback(cpId);
  };

  return (
    <div className="panel-layout">
      <div className="panel-header">
        <div className="diff-summary">
          <span className="panel-title">git diff</span>
          {diff && diff.is_git_repo && (
            <>
              <span className="stat-add">+{diff.total_additions}</span>
              <span className="stat-del">-{diff.total_deletions}</span>
              <span className="meta-pill">{diff.total_files} files</span>
            </>
          )}
        </div>
        <button
          type="button"
          className="icon-btn"
          onClick={() => void onRefresh()}
          disabled={loading}
          aria-label="Refresh diff"
        >
          <RefreshCw size={16} className={loading ? "spin" : ""} />
        </button>
      </div>

      {latestCheckpoint && (
        <div className="checkpoint-bar">
          {confirmCpId === latestCheckpoint.id ? (
            <div className="rollback-confirm">
              <span>最新チェックポイント ({latestCheckpoint.id.slice(0, 8)}) に戻しますか？</span>
              <div className="rollback-confirm-actions">
                <button
                  type="button"
                  className="btn btn-sm btn-ghost"
                  onClick={() => setConfirmCpId(null)}
                >
                  キャンセル
                </button>
                <button
                  type="button"
                  className="btn btn-sm btn-reject"
                  disabled={rollbackBlocked}
                  onClick={() => void handleConfirmRollback(latestCheckpoint.id)}
                >
                  復元実行
                </button>
              </div>
            </div>
          ) : (
            <button
              type="button"
              className="btn btn-rollback full-width"
              disabled={rollbackBlocked}
              onClick={() => setConfirmCpId(latestCheckpoint.id)}
            >
              <RotateCcw size={16} />
              <span>
                最新チェックポイントへロールバック ({latestCheckpoint.id.slice(0, 8)})
              </span>
            </button>
          )}

          {diff && diff.checkpoints.length > 1 && (
            <div className="cp-history">
              <button
                type="button"
                className="cp-history-toggle"
                onClick={() => setShowHistory((v) => !v)}
              >
                {showHistory ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                <span>チェックポイント履歴 ({diff.checkpoints.length})</span>
              </button>
              {showHistory && (
                <ul className="cp-list">
                  {diff.checkpoints.map((cp) => (
                    <li key={cp.id} className="cp-item">
                      <div className="cp-meta">
                        <code>{cp.id.slice(0, 8)}</code>
                        <span className="cp-reason">{cp.reason}</span>
                      </div>
                      <button
                        type="button"
                        className="btn btn-sm btn-ghost"
                        disabled={rollbackBlocked}
                        onClick={() => void handleConfirmRollback(cp.id)}
                      >
                        復元
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </div>
      )}

      <div className="panel-scroll">
        {!diff ? (
          <div className="empty-state">
            <p className="empty-desc">読み込み中...</p>
          </div>
        ) : !diff.is_git_repo ? (
          <div className="error-banner">
            対象プロジェクトがGitリポジトリではないため、Diff / ロールバックは利用できません。
          </div>
        ) : diff.files.length === 0 ? (
          <div className="empty-state">
            <p className="empty-title">差分はありません</p>
            <p className="empty-desc">
              作業ツリーはクリーンです（HEADと一致）。
            </p>
          </div>
        ) : (
          <div className="diff-file-list">
            {diff.files.map((file) => (
              <details key={file.path} className="diff-file-card" open>
                <summary className="diff-file-header">
                  <span className={`file-status status-${file.status}`}>
                    {file.status.toUpperCase()}
                  </span>
                  <span className="diff-file-path">{file.path}</span>
                  <span className="diff-file-stats">
                    <span className="stat-add">+{file.additions}</span>{" "}
                    <span className="stat-del">-{file.deletions}</span>
                  </span>
                </summary>
                <div className="diff-scroll">
                  <DiffLines diff={file.diff} />
                </div>
              </details>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
