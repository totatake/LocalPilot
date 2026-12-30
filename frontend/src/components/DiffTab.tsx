import { useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  Eye,
  RefreshCw,
  RotateCcw,
  WrapText,
} from "lucide-react";
import type { DiffResponse, SessionState } from "../types";
import { DiffViewer } from "./DiffViewer";

interface DiffTabProps {
  diff: DiffResponse | null;
  state: SessionState;
  loading: boolean;
  busy: boolean;
  onRefresh: () => Promise<void>;
  onLoadCheckpointDiff: (checkpointId: string) => Promise<DiffResponse>;
  onRollback: (checkpointId: string) => Promise<void>;
}

export function DiffTab({
  diff,
  state,
  loading,
  busy,
  onRefresh,
  onLoadCheckpointDiff,
  onRollback,
}: DiffTabProps) {
  const [confirmCpId, setConfirmCpId] = useState<string | null>(null);
  const [showHistory, setShowHistory] = useState(false);
  const [wrapLines, setWrapLines] = useState(false);
  const [allExpanded, setAllExpanded] = useState(true);
  const [fileOpenMap, setFileOpenMap] = useState<Record<string, boolean>>({});
  const [previewCpId, setPreviewCpId] = useState<string | null>(null);
  const [previewDiff, setPreviewDiff] = useState<DiffResponse | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);

  const latestCheckpoint = diff?.checkpoints?.[0] ?? null;
  const rollbackBlocked = state === "EXECUTING" || busy;

  const isFileOpen = (path: string) =>
    path in fileOpenMap ? fileOpenMap[path] : allExpanded;

  const toggleAllFiles = () => {
    const next = !allExpanded;
    setAllExpanded(next);
    setFileOpenMap({});
  };

  const handleConfirmRollback = async (cpId: string) => {
    setConfirmCpId(null);
    setPreviewCpId(null);
    setPreviewDiff(null);
    await onRollback(cpId);
  };

  const handlePreviewCheckpoint = async (cpId: string) => {
    if (previewCpId === cpId) {
      setPreviewCpId(null);
      setPreviewDiff(null);
      return;
    }
    setPreviewCpId(cpId);
    setPreviewLoading(true);
    try {
      const data = await onLoadCheckpointDiff(cpId);
      setPreviewDiff(data);
    } finally {
      setPreviewLoading(false);
    }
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
        <div className="header-btn-group">
          {diff && diff.files.length > 0 && (
            <>
              <button
                type="button"
                className="btn btn-sm btn-ghost"
                onClick={toggleAllFiles}
              >
                {allExpanded ? "折りたたむ" : "すべて展開"}
              </button>
              <button
                type="button"
                className={`icon-btn compact ${wrapLines ? "active-toggle" : ""}`}
                onClick={() => setWrapLines((v) => !v)}
                title="折り返し切替"
                aria-label="Toggle line wrap"
              >
                <WrapText size={15} />
              </button>
            </>
          )}
          <button
            type="button"
            className="icon-btn compact"
            onClick={() => void onRefresh()}
            disabled={loading}
            aria-label="Refresh diff"
          >
            <RefreshCw size={15} className={loading ? "spin" : ""} />
          </button>
        </div>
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

          {diff && diff.checkpoints.length > 0 && (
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
                  {diff.checkpoints.map((cp) => {
                    const isPreviewing = previewCpId === cp.id;
                    return (
                      <li key={cp.id} className="cp-item-block">
                        <div className="cp-item">
                          <div className="cp-meta">
                            <code>{cp.id.slice(0, 8)}</code>
                            <span className="cp-reason">{cp.reason}</span>
                          </div>
                          <div className="cp-actions">
                            <button
                              type="button"
                              className={`btn btn-sm btn-ghost ${isPreviewing ? "active-toggle" : ""}`}
                              onClick={() => void handlePreviewCheckpoint(cp.id)}
                              title="変更プレビュー"
                            >
                              <Eye size={13} />
                              <span>プレビュー</span>
                            </button>
                            <button
                              type="button"
                              className="btn btn-sm btn-reject"
                              disabled={rollbackBlocked}
                              onClick={() => void handleConfirmRollback(cp.id)}
                            >
                              復元
                            </button>
                          </div>
                        </div>

                        {isPreviewing && (
                          <div className="cp-preview-box">
                            {previewLoading ? (
                              <div className="status-inline">
                                <span className="spinner" />
                                <span>差分を計算中...</span>
                              </div>
                            ) : previewDiff && previewDiff.files.length === 0 ? (
                              <p className="cp-preview-empty">
                                現在の作業ツリーと同一です（変更なし）。
                              </p>
                            ) : previewDiff ? (
                              <div className="cp-preview-files">
                                <div className="cp-preview-summary">
                                  この復元による変更:{" "}
                                  <span className="stat-add">+{previewDiff.total_additions}</span>{" "}
                                  <span className="stat-del">-{previewDiff.total_deletions}</span>{" "}
                                  ({previewDiff.total_files} files)
                                </div>
                                {previewDiff.files.map((pf) => (
                                  <div key={pf.path} className="cp-preview-file">
                                    <div className="cp-preview-file-title">{pf.path}</div>
                                    <DiffViewer
                                      diff={pf.diff}
                                      filePath={pf.path}
                                      wrapLines={wrapLines}
                                    />
                                  </div>
                                ))}
                              </div>
                            ) : null}
                          </div>
                        )}
                      </li>
                    );
                  })}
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
            {diff.files.map((file) => {
              const open = isFileOpen(file.path);
              return (
                <div key={file.path} className="diff-file-card">
                  <button
                    type="button"
                    className="diff-file-header"
                    onClick={() =>
                      setFileOpenMap((prev) => ({ ...prev, [file.path]: !open }))
                    }
                    aria-expanded={open}
                  >
                    {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                    <span className={`file-status status-${file.status}`}>
                      {file.status.toUpperCase()}
                    </span>
                    <span className="diff-file-path">{file.path}</span>
                    <span className="diff-file-stats">
                      <span className="stat-add">+{file.additions}</span>{" "}
                      <span className="stat-del">-{file.deletions}</span>
                    </span>
                  </button>
                  {open && (
                    <DiffViewer
                      diff={file.diff}
                      filePath={file.path}
                      wrapLines={wrapLines}
                    />
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
