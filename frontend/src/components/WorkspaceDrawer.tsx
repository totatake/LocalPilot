import { useState } from "react";
import {
  AlertTriangle,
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
  ProjectCandidate,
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
  onDeleteProject: (
    projectId: string,
    deleteFiles?: boolean,
    confirmName?: string
  ) => Promise<void>;
  onDeleteDirectory: (name: string, confirmName: string) => Promise<void>;
  onSelectSession: (sessionId: string) => Promise<void>;
  onCreateSession: (projectId: string) => Promise<void>;
  onCancelSession: (sessionId: string) => Promise<void>;
  onDeleteSession: (sessionId: string) => Promise<void>;
}

type AddMode = "init" | "discover" | "clone";

type DeleteTarget =
  | {
      kind: "project";
      project: ProjectRecord;
      folderName: string;
    }
  | {
      kind: "directory";
      candidate: ProjectCandidate;
      folderName: string;
    };

function extractBaseName(path: string): string {
  const trimmed = path.replace(/\/+$/, "");
  const idx = trimmed.lastIndexOf("/");
  return idx >= 0 ? trimmed.slice(idx + 1) : trimmed;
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
  onDeleteDirectory,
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

  // Safe deletion confirmation modal state
  const [deleteTarget, setDeleteTarget] = useState<DeleteTarget | null>(null);
  const [alsoDeleteFiles, setAlsoDeleteFiles] = useState(false);
  const [confirmFolderInput, setConfirmFolderInput] = useState("");

  if (!open) return null;

  const projectNameById = new Map(projects.map((p) => [p.id, p.name]));
  const targetProjectId =
    activeProjectId !== "all" ? activeProjectId : projects[0]?.id ?? "default";

  const openProjectDeleteDialog = (project: ProjectRecord) => {
    setDeleteTarget({
      kind: "project",
      project,
      folderName: project.folder_name || extractBaseName(project.path),
    });
    setAlsoDeleteFiles(false);
    setConfirmFolderInput("");
  };

  const openDirectoryDeleteDialog = (candidate: ProjectCandidate) => {
    setDeleteTarget({
      kind: "directory",
      candidate,
      folderName: candidate.name,
    });
    setAlsoDeleteFiles(true);
    setConfirmFolderInput("");
  };

  const closeDeleteDialog = () => {
    setDeleteTarget(null);
    setAlsoDeleteFiles(false);
    setConfirmFolderInput("");
  };

  const handleConfirmDelete = async () => {
    if (!deleteTarget) return;
    if (deleteTarget.kind === "directory") {
      if (confirmFolderInput.trim() !== deleteTarget.folderName) return;
      await onDeleteDirectory(deleteTarget.candidate.name, confirmFolderInput.trim());
      closeDeleteDialog();
      return;
    }
    if (alsoDeleteFiles) {
      if (confirmFolderInput.trim() !== deleteTarget.folderName) return;
      await onDeleteProject(
        deleteTarget.project.id,
        true,
        confirmFolderInput.trim()
      );
      closeDeleteDialog();
      return;
    }
    await onDeleteProject(deleteTarget.project.id, false);
    closeDeleteDialog();
  };

  const requiresNameMatch =
    deleteTarget !== null &&
    (deleteTarget.kind === "directory" || alsoDeleteFiles);
  const confirmReady =
    deleteTarget !== null &&
    (!requiresNameMatch || confirmFolderInput.trim() === deleteTarget.folderName);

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
                            <div className="discover-actions">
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
                              {c.can_delete_directory && (
                                <button
                                  type="button"
                                  className="icon-btn-plain danger"
                                  disabled={busy}
                                  onClick={() => openDirectoryDeleteDialog(c)}
                                  title="ディレクトリを削除"
                                  aria-label={`Delete directory ${c.name}`}
                                >
                                  <Trash2 size={14} />
                                </button>
                              )}
                            </div>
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
                      className="icon-btn-plain danger"
                      disabled={busy || p.active_session_count > 0}
                      onClick={() => openProjectDeleteDialog(p)}
                      title="プロジェクト削除 / 登録解除"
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

      {deleteTarget && (
        <div
          className="confirm-dialog-backdrop"
          onClick={(e) => {
            e.stopPropagation();
            if (!busy) closeDeleteDialog();
          }}
          role="alertdialog"
          aria-modal="true"
        >
          <div className="confirm-dialog" onClick={(e) => e.stopPropagation()}>
            <div className="confirm-dialog-header">
              <span className="confirm-dialog-title">
                <AlertTriangle size={16} />
                {deleteTarget.kind === "directory"
                  ? "ディレクトリの完全削除"
                  : "プロジェクトの削除確認"}
              </span>
              <button
                type="button"
                className="icon-btn-plain"
                disabled={busy}
                onClick={closeDeleteDialog}
                aria-label="Close confirmation dialog"
              >
                <X size={16} />
              </button>
            </div>

            {deleteTarget.kind === "project" ? (
              <>
                <p className="confirm-dialog-text">
                  <strong>{deleteTarget.project.name}</strong> を LocalPilot から登録解除します。通常はディスク上のフォルダ・ファイルは保持されます。
                </p>
                <div className="confirm-dialog-path">{deleteTarget.project.path}</div>
                {deleteTarget.project.can_delete_directory && (
                  <div className="danger-box">
                    <label className="add-checkbox-row">
                      <input
                        type="checkbox"
                        checked={alsoDeleteFiles}
                        disabled={busy}
                        onChange={(e) => {
                          setAlsoDeleteFiles(e.target.checked);
                          if (!e.target.checked) setConfirmFolderInput("");
                        }}
                      />
                      <span>ディスク上のディレクトリごと完全削除する（復元不可）</span>
                    </label>
                    {alsoDeleteFiles && (
                      <>
                        <p className="danger-warning-text">
                          確認のため、フォルダ名 <code>{deleteTarget.folderName}</code> を正確に入力してください。
                        </p>
                        <input
                          type="text"
                          className="text-input danger-confirm-input"
                          placeholder={deleteTarget.folderName}
                          value={confirmFolderInput}
                          disabled={busy}
                          onChange={(e) => setConfirmFolderInput(e.target.value)}
                          autoComplete="off"
                          spellCheck={false}
                        />
                      </>
                    )}
                  </div>
                )}
              </>
            ) : (
              <>
                <p className="confirm-dialog-text">
                  <code>PROJECT_BASE_DIR</code> 配下のディレクトリを完全に削除します。この操作は元に戻せません。
                  {deleteTarget.candidate.already_registered && "（登録済みプロジェクトの登録も同時に解除されます）"}
                </p>
                <div className="confirm-dialog-path">{deleteTarget.candidate.path}</div>
                <div className="danger-box">
                  <p className="danger-warning-text">
                    誤削除防止のため、フォルダ名 <code>{deleteTarget.folderName}</code> を正確に入力してください。
                  </p>
                  <input
                    type="text"
                    className="text-input danger-confirm-input"
                    placeholder={deleteTarget.folderName}
                    value={confirmFolderInput}
                    disabled={busy}
                    onChange={(e) => setConfirmFolderInput(e.target.value)}
                    autoComplete="off"
                    spellCheck={false}
                  />
                </div>
              </>
            )}

            <div className="confirm-dialog-actions">
              <button
                type="button"
                className="btn btn-sm btn-ghost"
                disabled={busy}
                onClick={closeDeleteDialog}
              >
                キャンセル
              </button>
              <button
                type="button"
                className={`btn btn-sm ${requiresNameMatch ? "btn-danger" : "btn-primary"}`}
                disabled={busy || !confirmReady}
                onClick={() => void handleConfirmDelete()}
              >
                {deleteTarget.kind === "directory"
                  ? "完全に削除する"
                  : alsoDeleteFiles
                    ? "完全削除する"
                    : "登録のみ解除"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
