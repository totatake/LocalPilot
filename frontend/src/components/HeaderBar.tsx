import { Download, Layers, Plus, SlidersHorizontal, Square } from "lucide-react";
import type { SSEConnectionStatus, SessionState, SessionSummary } from "../types";

interface HeaderBarProps {
  sessions: SessionSummary[];
  activeSessionId: string | null;
  state: SessionState;
  sseStatus: SSEConnectionStatus;
  projectName: string;
  otherActiveCount: number;
  canInstallPwa: boolean;
  onInstallPwa: () => void;
  onOpenDrawer: () => void;
  onOpenSettings: () => void;
  onSelectSession: (sessionId: string) => void;
  onCreateSession: () => void;
  onCancel: () => void;
}

const STATE_LABELS: Record<SessionState, string> = {
  IDLE: "IDLE",
  PLANNING: "PLANNING",
  WAITING_PLAN_APPROVAL: "PLAN WAIT",
  EXECUTING: "EXECUTING",
  WAITING_TOOL_APPROVAL: "APPROVAL",
  COMPLETED: "DONE",
  ERROR: "ERROR",
};

export function HeaderBar({
  sessions,
  activeSessionId,
  state,
  sseStatus,
  projectName,
  otherActiveCount,
  canInstallPwa,
  onInstallPwa,
  onOpenDrawer,
  onOpenSettings,
  onSelectSession,
  onCreateSession,
  onCancel,
}: HeaderBarProps) {
  const isActive =
    state === "PLANNING" ||
    state === "EXECUTING" ||
    state === "WAITING_TOOL_APPROVAL";

  return (
    <header className="header-bar">
      <div className="header-top">
        <div className="brand-group">
          <span
            className={`sse-dot sse-${sseStatus}`}
            title={`SSE: ${sseStatus}`}
            aria-label={`SSE ${sseStatus}`}
          />
          <span className="brand-title">LocalPilot</span>
          {projectName && (
            <button
              type="button"
              className="project-pill-btn"
              onClick={onOpenDrawer}
              title="プロジェクト・並列セッション切替"
            >
              {projectName}
            </button>
          )}
        </div>
        <div className="header-actions">
          {canInstallPwa && (
            <button
              type="button"
              className="icon-btn compact"
              onClick={onInstallPwa}
              title="ホーム画面に追加"
              aria-label="Install app"
            >
              <Download size={14} />
            </button>
          )}
          <button
            type="button"
            className="icon-btn compact"
            onClick={onOpenSettings}
            title="設定（モデル・圧縮・通知）"
            aria-label="Open settings"
          >
            <SlidersHorizontal size={14} />
          </button>
          <span className={`state-badge state-${state.toLowerCase()}`}>
            {STATE_LABELS[state]}
          </span>
          {isActive && (
            <button
              type="button"
              className="icon-btn danger-outline"
              onClick={onCancel}
              title="実行を停止"
              aria-label="Stop agent"
            >
              <Square size={14} fill="currentColor" />
            </button>
          )}
        </div>
      </div>

      <div className="header-session-row">
        <button
          type="button"
          className="icon-btn drawer-trigger"
          onClick={onOpenDrawer}
          title="プロジェクト & 並列セッション一覧"
          aria-label="Open workspace drawer"
        >
          <Layers size={16} />
          {otherActiveCount > 0 && (
            <span className="drawer-badge">{otherActiveCount}</span>
          )}
        </button>

        <select
          className="session-select"
          value={activeSessionId ?? ""}
          onChange={(e) => onSelectSession(e.target.value)}
          aria-label="セッション切り替え"
        >
          {sessions.length === 0 && <option value="">セッションなし</option>}
          {sessions.map((s) => {
            const activeMark =
              s.is_running ||
              s.state === "PLANNING" ||
              s.state === "EXECUTING" ||
              s.state === "WAITING_PLAN_APPROVAL" ||
              s.state === "WAITING_TOOL_APPROVAL"
                ? "● "
                : "";
            return (
              <option key={s.id} value={s.id}>
                {activeMark}
                {s.title}
              </option>
            );
          })}
        </select>
        <button
          type="button"
          className="icon-btn"
          onClick={onCreateSession}
          title="新規セッション"
          aria-label="New session"
        >
          <Plus size={18} />
        </button>
      </div>
    </header>
  );
}
