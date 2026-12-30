import { useState } from "react";
import {
  FolderGit2,
  FolderPlus,
  Plus,
  RefreshCw,
  Square,
  Trash2,
  X,
} from "lucide-react";
import type {
  DiscoverProjectsResponse,
  ProjectRecord,
  SessionState,
  SessionSummary,
} from "../types";

interface WorkspaceDrawerProps {
  open: boolean;
  projects: ProjectRecord[];
  sessions: SessionSummary[];
  discovery: DiscoverProjectsResponse | null;
  activeProjectId: string;
  activeSessionId: string | null;
  busy: boolean;
  onClose: () => void;
  onSelectProjectFilter: (projectId: string) => void;
  onRefreshDiscovery: () => Promise<void>;
  onAddProject: (path: string, name?: string) => Promise<void>;
  onInitProject: (
    name: string,
    description: string,
    initGit: boolean,
    startSession: boolean
  ) => Promise<void>;
  onCloneProject: (url: string, name?: string) => Promise<void>;
  onDeleteProject: (projectId: string) => Promise<void>;
  onSelectSession: (sessionId: string) => Promise<void>;
  onCreateSession: (projectId: string) => Promise<void>;
  onCancelSession: (sessionId: string) => Promise<void>;
  onDeleteSession: (sessionId: string) => Promise<void>;
}

type AddMode = "init" | "discover" | "clone";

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
  discovery,
  activeProjectId,
  activeSessionId,
  busy,
  onClose,
  onSelectProjectFilter,
  onRefreshDiscovery,
  onAddProject,
  onInitProject,
  onCloneProject,
  onDeleteProject,
  onSelectSession,
  onCreateSession,
  onCancelSession,
  onDeleteSession,
}: WorkspaceDrawerProps) {
  const [showAddForm, setShowAddForm] = useState(false);
  const [addMode, setAddMode] = useState<AddMode>("init");

  // Init form state
  const [initName, setInitName] = useState("");
  const [initDesc, setInitDesc] = useState("");
  const [initGit, setInitGit] = useState(true);
  const [startSessionAfterInit, setStartSessionAfterInit] = useState(true);

  // Clone form state
  const [cloneUrl, setCloneUrl] = useState("");
  const [cloneName, setCloneName] = useState("");

  // Manual path form state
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

  const baseDirLabel = discovery?.base_dir ?? "<PROJECT_BASE_DIR>";

  const handleInitSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = initName.trim();
    if (!trimmed) return;
    await onInitProject(trimmed, initDesc.trim(), initGit, startSessionAfterInit);
    setInitName("");
    setInitDesc("");
    setShowAddForm(false);
  };

  const handleCloneSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmedUrl = cloneUrl.trim();
    if (!trimmedUrl) return;
    await onCloneProject(trimmedUrl, cloneName.trim() || undefined);
    setCloneUrl("");
    setCloneName("");
    setShowAddForm(false);
  };

  const handleManualAddSubmit = async (e: React.FormEvent) => {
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
                onClick={() => {
                  const next = !showAddForm;
                  setShowAddForm(next);
                  if (next) void onRefreshDiscovery();
                }}
              >
                <FolderPlus size={14} />
                <span>追加</span>
              </button>
            </div>

            {(showAddForm || projects.length === 0) && (
              <div className="add-project-form">
                <div className="add-mode-tabs" role="tablist">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={addMode === "init"}
                    className={`add-mode-tab ${addMode === "init" ? "active" : ""}`}
                    onClick={() => setAddMode("init")}
                  >
                    新規作成
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={addMode === "discover"}
                    className={`add-mode-tab ${addMode === "discover" ? "active" : ""}`}
                    onClick={() => {
                      setAddMode("discover");
                      void onRefreshDiscovery();
                    }}
                  >
                    フォルダ選択
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={addMode === "clone"}
                    className={`add-mode-tab ${addMode === "clone" ? "active" : ""}`}
                    onClick={() => setAddMode("clone")}
                  >
                    Git Clone
                  </button>
                </div>

                {addMode === "init" && (
                  <form className="add-project-subform" onSubmit={(e) => void handleInitSubmit(e)}>
                    <div className="add-path-hint">
                      作成先: {baseDirLabel}/{initName.trim() || "<プロジェクト名>"}
                    </div>
                    <input
                      type="text"
                      className="text-input"
                      placeholder="プロジェクト名（例: MyNewApp）"
                      value={initName}
                      onChange={(e) => setInitName(e.target.value)}
                      disabled={busy}
                    />
                    <input
                      type="text"
                      className="text-input"
                      placeholder="説明（任意）"
                      value={initDesc}
                      onChange={(e) => setInitDesc(e.target.value)}
                      disabled={busy}
                    />
                    <label className="add-checkbox-row">
                      <input
                        type="checkbox"
                        checked={initGit}
                        onChange={(e) => setInitGit(e.target.checked)}
                        disabled={busy}
                      />
                      <span>Git 初期化（git init + 初回コミット）</span>
                    </label>
                    <label className="add-checkbox-row">
                      <input
                        type="checkbox"
                        checked={startSessionAfterInit}
                        onChange={(e) => setStartSessionAfterInit(e.target.checked)}
                        disabled={busy}
                      />
                      <span>作成後に新規セッションを開始</span>
                    </label>
                    <div className="add-project-actions">
                      <button
                        type="button"
                        className="btn btn-sm btn-ghost"
                        onClick={() =>
                          projects.length === 0 ? onClose() : setShowAddForm(false)
                        }
                      >
                        キャンセル
                      </button>
                      <button
                        type="submit"
                        className="btn btn-sm btn-primary"
                        disabled={busy || !initName.trim()}
                      >
                        {startSessionAfterInit ? "作成して開始" : "作成して登録"}
                      </button>
                    </div>
                  </form>
                )}

                {addMode === "discover" && (
                  <div className="add-project-subform">
                    <div className="discover-header">
                      <span className="add-path-hint">ベース: {baseDirLabel}</span>
                      <button
                        type="button"
                        className="icon-btn-plain"
                        disabled={busy}
                        onClick={() => void onRefreshDiscovery()}
                        title="フォルダ一覧を更新"
                        aria-label="Refresh project candidates"
                      >
                        <RefreshCw size={14} />
                      </button>
                    </div>

                    {!discovery?.exists ? (
                      <p className="empty-desc">
                        ベースディレクトリが見つかりません。<code>.env</code> の <code>PROJECT_BASE_DIR</code> を確認するか、「新規作成」で作成してください。
                      </p>
                    ) : discovery.candidates.length === 0 ? (
                      <p className="empty-desc">
                        ベースディレクトリ直下にサブフォルダがありません。
                      </p>
                    ) : (
                      <ul className="discover-list">
                        {discovery.candidates.map((c) => (
                          <li key={c.path} className="discover-row">
                            <div className="discover-info">
                              <span className="discover-name">{c.name}</span>
                              <span
                                className={`mini-tag ${c.is_git_repo ? "" : "warn"}`}
                              >
                                {c.is_git_repo ? "git" : "non-git"}
                              </span>
                            </div>
                            {c.already_registered ? (
                              <span className="discover-registered">登録済</span>
                            ) : (
                              <button
                                type="button"
                                className="btn btn-sm btn-primary"
                                disabled={busy}
                                onClick={() => void onAddProject(c.path, c.name)}
                              >
                                登録
                              </button>
                            )}
                          </li>
                        ))}
                      </ul>
                    )}

                    <details className="manual-path-details">
                      <summary>絶対パスを直接指定</summary>
                      <form
                        className="add-project-subform"
                        onSubmit={(e) => void handleManualAddSubmit(e)}
                      >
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
                            onClick={() =>
                              projects.length === 0 ? onClose() : setShowAddForm(false)
                            }
                          >
                            閉じる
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
                    </details>
                  </div>
                )}

                {addMode === "clone" && (
                  <form
                    className="add-project-subform"
                    onSubmit={(e) => void handleCloneSubmit(e)}
                  >
                    <div className="add-path-hint">
                      クローン先: {baseDirLabel}/{cloneName.trim() || "<リポジトリ名>"}
                    </div>
                    <input
                      type="text"
                      className="text-input"
                      placeholder="https://github.com/user/Repo.git"
                      value={cloneUrl}
                      onChange={(e) => setCloneUrl(e.target.value)}
                      disabled={busy}
                    />
                    <input
                      type="text"
                      className="text-input"
                      placeholder="フォルダ名（任意・空欄で自動取得）"
                      value={cloneName}
                      onChange={(e) => setCloneName(e.target.value)}
                      disabled={busy}
                    />
                    <div className="add-project-actions">
                      <button
                        type="button"
                        className="btn btn-sm btn-ghost"
                        onClick={() =>
                          projects.length === 0 ? onClose() : setShowAddForm(false)
                        }
                      >
                        キャンセル
                      </button>
                      <button
                        type="submit"
                        className="btn btn-sm btn-primary"
                        disabled={busy || !cloneUrl.trim()}
                      >
                        Clone して登録
                      </button>
                    </div>
                  </form>
                )}
              </div>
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
