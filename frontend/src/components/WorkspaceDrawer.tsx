import { useState } from "react";
import {
  FolderGit2,
  FolderPlus,
  Plus,
  Square,
  Trash2,
  X,
} from "lucide-react";
import type { ProjectRecord, SessionState, SessionSummary } from "../types";

interface WorkspaceDrawerProps {
  open: boolean;
  projects: ProjectRecord[];
  sessions: SessionSummary[];
  activeProjectId: string;
  activeSessionId: string | null;
  busy: boolean;
  onClose: () => void;
  onSelectProjectFilter: (projectId: string) => void;
  onAddProject: (path: string, name?: string) => Promise<void>;
  onDeleteProject: (projectId: string) => Promise<void>;
  onSelectSession: (sessionId: string) => Promise<void>;
  onCreateSession: (projectId: string) => Promise<void>;
  onCancelSession: (sessionId: string) => Promise<void>;
  onDeleteSession: (sessionId: string) => Promise<void>;
}

const SHORT_STATE: Record<SessionState, string> = {
  IDLE: "IDLE",
  PLANNING: "PLAN",
  WAITING_PLAN_APPROVAL: "PLAN WAIT",
  EXECUTING: "EXEC",
  WAITING_TOOL_APPROVAL: "APPROVAL",
  COMPLETED: "DONE",
  ERROR: "ERROR",
};

export function WorkspaceDrawer({
  open,
  projects,
  sessions,
  activeProjectId,
  activeSessionId,
  busy,
  onClose,
  onSelectProjectFilter,
  onAddProject,
  onDeleteProject,
  onSelectSession,
  onCreateSession,
  onCancelSession,
  onDeleteSession,
}: WorkspaceDrawerProps) {
  const [showAddForm, setShowAddForm] = useState(false);
  const [newPath, setNewPath] = useState("");
  const [newName, setNewName] = useState("");

  if (!open) return null;

  const projectNameById = new Map(projects.map((p) => [p.id, p.name]));
  const targetProjectId =
    activeProjectId !== "all" ? activeProjectId : projects[0]?.id ?? "default";

  const visibleSessions =
    activeProjectId === "all"
      ? sessions
      : sessions.filter((s) => s.project_id === activeProjectId);

  const handleAddSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = newPath.trim();
    if (!trimmed) return;
    await onAddProject(trimmed, newName.trim() || undefined);
    setNewPath("");
    setNewName("");
    setShowAddForm(false);
  };

  return (
    <div className="drawer-backdrop" onClick={onClose} role="dialog" aria-modal="true">
      <aside className="drawer-panel" onClick={(e) => e.stopPropagation()}>
        <div className="drawer-header">
          <span className="drawer-title">プロジェクト & セッション</span>
          <button
            type="button"
            className="icon-btn"
            onClick={onClose}
            aria-label="Close drawer"
          >
            <X size={18} />
          </button>
        </div>

        <div className="drawer-scroll">
          <section className="drawer-section">
            <div className="drawer-section-header">
              <span>プロジェクト ({projects.length})</span>
              <button
                type="button"
                className="btn btn-sm btn-ghost"
                onClick={() => setShowAddForm((v) => !v)}
              >
                <FolderPlus size={14} />
                <span>追加</span>
              </button>
            </div>

            {showAddForm && (
              <form className="add-project-form" onSubmit={(e) => void handleAddSubmit(e)}>
                <input
                  type="text"
                  className="text-input"
                  placeholder="絶対パス（例: /home/user/projects/app）"
                  value={newPath}
                  onChange={(e) => setNewPath(e.target.value)}
                  disabled={busy}
                />
                <input
                  type="text"
                  className="text-input"
                  placeholder="表示名（任意）"
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                  disabled={busy}
                />
                <div className="add-project-actions">
                  <button
                    type="button"
                    className="btn btn-sm btn-ghost"
                    onClick={() => setShowAddForm(false)}
                  >
                    キャンセル
                  </button>
                  <button
                    type="submit"
                    className="btn btn-sm btn-primary"
                    disabled={busy || !newPath.trim()}
                  >
                    登録
                  </button>
                </div>
              </form>
            )}

            <div className="project-chip-list">
              <button
                type="button"
                className={`project-chip ${activeProjectId === "all" ? "active" : ""}`}
                onClick={() => onSelectProjectFilter("all")}
              >
                <span>すべて</span>
                <span className="tab-count">{sessions.length}</span>
              </button>

              {projects.map((p) => (
                <div
                  key={p.id}
                  className={`project-row ${activeProjectId === p.id ? "active" : ""}`}
                >
                  <button
                    type="button"
                    className="project-row-main"
                    onClick={() => onSelectProjectFilter(p.id)}
                  >
                    <FolderGit2 size={15} />
                    <div className="project-row-text">
                      <span className="project-row-name">
                        {p.name}
                        {p.is_default && <span className="mini-tag">DEFAULT</span>}
                        {!p.exists && <span className="mini-tag warn">MISSING</span>}
                      </span>
                      <span className="project-row-path">{p.path}</span>
                    </div>
                    <span className="project-counts">
                      {p.active_session_count > 0 && (
                        <span className="running-pill">{p.active_session_count} run</span>
                      )}
                      <span className="tab-count">{p.total_session_count}</span>
                    </span>
                  </button>
                  {!p.is_default && (
                    <button
                      type="button"
                      className="icon-btn-plain"
                      disabled={busy || p.active_session_count > 0}
                      onClick={() => void onDeleteProject(p.id)}
                      title="プロジェクト登録解除"
                      aria-label={`Delete project ${p.name}`}
                    >
                      <Trash2 size={14} />
                    </button>
                  )}
                </div>
              ))}
            </div>
          </section>

          <section className="drawer-section">
            <div className="drawer-section-header">
              <span>セッション ({visibleSessions.length})</span>
              <button
                type="button"
                className="btn btn-sm btn-primary"
                disabled={busy}
                onClick={() => {
                  void onCreateSession(targetProjectId);
                  onClose();
                }}
              >
                <Plus size={14} />
                <span>新規</span>
              </button>
            </div>

            {visibleSessions.length === 0 ? (
              <p className="empty-desc">このプロジェクトのセッションはありません。</p>
            ) : (
              <div className="session-card-list">
                {visibleSessions.map((s) => {
                  const isActive = s.id === activeSessionId;
                  const canStop =
                    s.is_running ||
                    s.state === "PLANNING" ||
                    s.state === "EXECUTING" ||
                    s.state === "WAITING_TOOL_APPROVAL";
                  return (
                    <div
                      key={s.id}
                      className={`session-card ${isActive ? "active" : ""}`}
                    >
                      <button
                        type="button"
                        className="session-card-main"
                        onClick={() => {
                          void onSelectSession(s.id);
                          onClose();
                        }}
                      >
                        <div className="session-card-top">
                          <span className={`state-badge state-${s.state.toLowerCase()}`}>
                            {SHORT_STATE[s.state]}
                          </span>
                          <span className="session-proj-tag">
                            {projectNameById.get(s.project_id) ?? s.project_id}
                          </span>
                          {s.active_preview_count > 0 && (
                            <span className="running-pill">
                              preview:{s.active_preview_count}
                            </span>
                          )}
                        </div>
                        <div className="session-card-title">{s.title}</div>
                      </button>

                      <div className="session-card-actions">
                        {canStop ? (
                          <button
                            type="button"
                            className="icon-btn-plain danger"
                            disabled={busy}
                            onClick={() => void onCancelSession(s.id)}
                            title="停止"
                            aria-label="Stop session"
                          >
                            <Square size={14} fill="currentColor" />
                          </button>
                        ) : (
                          <button
                            type="button"
                            className="icon-btn-plain"
                            disabled={busy}
                            onClick={() => void onDeleteSession(s.id)}
                            title="削除"
                            aria-label="Delete session"
                          >
                            <Trash2 size={14} />
                          </button>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </section>
        </div>
      </aside>
    </div>
  );
}
