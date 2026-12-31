import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api/client";
import {
  OverviewEventStream,
  SessionEventStream,
  setStoredLastEventId,
} from "./api/sse";
import { ChatTab } from "./components/ChatTab";
import { DiffTab } from "./components/DiffTab";
import { HeaderBar } from "./components/HeaderBar";
import { PlanTab } from "./components/PlanTab";
import { SettingsModal } from "./components/SettingsModal";
import { TabBar } from "./components/TabBar";
import { TerminalTab } from "./components/TerminalTab";
import { WorkspaceDrawer } from "./components/WorkspaceDrawer";
import type {
  ApprovalRecord,
  CommandLogRecord,
  CommandStatus,
  ContextStatsResponse,
  DiffResponse,
  DiscoverProjectsResponse,
  MessageRecord,
  ModelsListResponse,
  PreviewUrlItem,
  ProjectRecord,
  PushConfigResponse,
  SSEConnectionStatus,
  SSEEventEnvelope,
  SessionDetail,
  SessionState,
  SessionSummary,
  TabId,
} from "./types";

interface StreamingBuffer {
  streamId: string;
  content: string;
  reasoning: string;
}

interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed" }>;
}

const VALID_TABS = new Set<TabId>(["chat", "plan", "diff", "terminal"]);

export function App() {
  const [projects, setProjects] = useState<ProjectRecord[]>([]);
  const [activeProjectFilter, setActiveProjectFilter] = useState<string>("all");
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);

  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [projectName, setProjectName] = useState("");
  const [activeTab, setActiveTab] = useState<TabId>("chat");

  const [state, setState] = useState<SessionState>("IDLE");
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [planMarkdown, setPlanMarkdown] = useState("");
  const [planVersion, setPlanVersion] = useState(0);
  const [currentModel, setCurrentModel] = useState("");
  const [currentPlanModel, setCurrentPlanModel] = useState<string | null>(null);
  const [defaultMaxAgentSteps, setDefaultMaxAgentSteps] = useState(80);
  const [sessionMaxSteps, setSessionMaxSteps] = useState<number | null>(null);
  const [lastActiveMode, setLastActiveMode] = useState<"plan" | "execute" | null>(null);
  const [contextSummary, setContextSummary] = useState("");
  const [messages, setMessages] = useState<MessageRecord[]>([]);
  const [pendingApproval, setPendingApproval] = useState<ApprovalRecord | null>(null);
  const [streaming, setStreaming] = useState<StreamingBuffer | null>(null);

  const [diff, setDiff] = useState<DiffResponse | null>(null);
  const [diffLoading, setDiffLoading] = useState(false);
  const [commands, setCommands] = useState<CommandLogRecord[]>([]);
  const [commandsLoading, setCommandsLoading] = useState(false);
  const [previews, setPreviews] = useState<PreviewUrlItem[]>([]);

  const [projectDiscovery, setProjectDiscovery] =
    useState<DiscoverProjectsResponse | null>(null);
  const [modelsInfo, setModelsInfo] = useState<ModelsListResponse | null>(null);
  const [contextStats, setContextStats] = useState<ContextStatsResponse | null>(null);
  const [pushConfig, setPushConfig] = useState<PushConfigResponse | null>(null);
  const [sttAvailable, setSttAvailable] = useState(false);
  const [voiceLang, setVoiceLang] = useState<string>(() => {
    try {
      return localStorage.getItem("localpilot:voiceLang") || "ja-JP";
    } catch {
      return "ja-JP";
    }
  });

  const [sseStatus, setSseStatus] = useState<SSEConnectionStatus>("disconnected");
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<string | null>(null);
  const [installPrompt, setInstallPrompt] = useState<BeforeInstallPromptEvent | null>(null);

  const streamRef = useRef<SessionEventStream | null>(null);
  const overviewRef = useRef<OverviewEventStream | null>(null);

  const showToast = useCallback((msg: string) => {
    setToast(msg);
    window.setTimeout(() => {
      setToast((prev) => (prev === msg ? null : prev));
    }, 3000);
  }, []);

  const refreshProjectsAndSessions = useCallback(async () => {
    const [projList, sessList] = await Promise.all([
      api.listProjects(),
      api.listSessions(),
    ]);
    setProjects(projList);
    setSessions(sessList);
    return { projList, sessList };
  }, []);

  const refreshProjectDiscovery = useCallback(async () => {
    try {
      const info = await api.discoverProjects();
      setProjectDiscovery(info);
    } catch (err) {
      showToast(`フォルダ一覧取得エラー: ${(err as Error).message}`);
    }
  }, [showToast]);

  const refreshModels = useCallback(async () => {
    try {
      const info = await api.listModels();
      setModelsInfo(info);
    } catch (err) {
      showToast(`モデル一覧取得エラー: ${(err as Error).message}`);
    }
  }, [showToast]);

  const refreshContextStats = useCallback(async (sessionId: string) => {
    try {
      const stats = await api.getContextStats(sessionId);
      setContextStats(stats);
      setContextSummary(stats.context_summary);
    } catch {
      // ignore transient errors
    }
  }, []);

  const refreshPushConfig = useCallback(async () => {
    try {
      const cfg = await api.getPushConfig();
      setPushConfig(cfg);
    } catch {
      // ignore transient errors
    }
  }, []);

  const loadDiff = useCallback(
    async (sessionId: string) => {
      setDiffLoading(true);
      try {
        const data = await api.getDiff(sessionId);
        setDiff(data);
      } catch (err) {
        showToast(`Diff取得エラー: ${(err as Error).message}`);
      } finally {
        setDiffLoading(false);
      }
    },
    [showToast]
  );

  const loadCommandsAndPreviews = useCallback(
    async (sessionId: string) => {
      setCommandsLoading(true);
      try {
        const [cmds, prevs] = await Promise.all([
          api.listCommands(sessionId),
          api.listPreviews(sessionId),
        ]);
        setCommands(cmds);
        setPreviews(prevs);
      } catch (err) {
        showToast(`ログ取得エラー: ${(err as Error).message}`);
      } finally {
        setCommandsLoading(false);
      }
    },
    [showToast]
  );

  const handleOverviewEvent = useCallback((ev: SSEEventEnvelope) => {
    if (!ev.session_id) return;
    const sid = ev.session_id;
    const p = ev.payload;

    if (ev.type === "state_changed") {
      const next = p.state as SessionState;
      setSessions((prev) =>
        prev.map((s) =>
          s.id === sid
            ? {
                ...s,
                state: next,
                is_running: next === "PLANNING" || next === "EXECUTING",
                error_message: (p.error_message as string | null) ?? null,
              }
            : s
        )
      );
      void api.listProjects().then(setProjects).catch(() => {});
    } else if (ev.type === "session_updated") {
      const title = typeof p.title === "string" ? p.title : undefined;
      const modelName = typeof p.model_name === "string" ? p.model_name : undefined;
      const hasPlanModel = "plan_model_name" in p;
      setSessions((prev) =>
        prev.map((s) =>
          s.id === sid
            ? {
                ...s,
                ...(title ? { title } : {}),
                ...(modelName !== undefined ? { model_name: modelName } : {}),
                ...(hasPlanModel
                  ? { plan_model_name: (p.plan_model_name as string | null) ?? null }
                  : {}),
              }
            : s
        )
      );
    } else if (
      ev.type === "approval_requested" ||
      ev.type === "approval_resolved" ||
      ev.type === "preview_url_detected" ||
      ev.type === "command_finished"
    ) {
      void api.listSessions().then(setSessions).catch(() => {});
    }
  }, []);

  const handleSSEEvent = useCallback(
    (sessionId: string, ev: SSEEventEnvelope) => {
      const p = ev.payload;

      switch (ev.type) {
        case "state_changed": {
          const next = p.state as SessionState;
          setState(next);
          setErrorMessage((p.error_message as string | null) ?? null);
          if (next === "PLANNING" || next === "WAITING_PLAN_APPROVAL") {
            setLastActiveMode("plan");
          } else if (next === "EXECUTING" || next === "WAITING_TOOL_APPROVAL") {
            setLastActiveMode("execute");
          }
          break;
        }
        case "session_updated": {
          if (typeof p.title === "string") {
            const title = p.title;
            setSessions((prev) =>
              prev.map((s) => (s.id === sessionId ? { ...s, title } : s))
            );
          }
          if (typeof p.model_name === "string") {
            setCurrentModel(p.model_name);
          }
          if ("plan_model_name" in p) {
            setCurrentPlanModel((p.plan_model_name as string | null) ?? null);
          }
          if ("max_agent_steps" in p) {
            setSessionMaxSteps((p.max_agent_steps as number | null) ?? null);
          }
          break;
        }
        case "context_compressed": {
          const summary = String(p.summary ?? "");
          setContextSummary(summary);
          void refreshContextStats(sessionId);
          void api
            .getSession(sessionId)
            .then((d) => setMessages(d.messages))
            .catch(() => {});
          showToast(
            `コンテキストを自動圧縮しました（${Number(p.compressed_count ?? 0)}件要約）`
          );
          break;
        }
        case "reasoning_delta": {
          const streamId = String(p.stream_id ?? "default");
          const text = String(p.text ?? "");
          setStreaming((prev) => {
            if (!prev || prev.streamId !== streamId) {
              return { streamId, content: "", reasoning: text };
            }
            return { ...prev, reasoning: prev.reasoning + text };
          });
          break;
        }
        case "token_delta": {
          const streamId = String(p.stream_id ?? "default");
          const text = String(p.text ?? "");
          setStreaming((prev) => {
            if (!prev || prev.streamId !== streamId) {
              return { streamId, content: text, reasoning: "" };
            }
            return { ...prev, content: prev.content + text };
          });
          break;
        }
        case "message_created": {
          const msg = p.message as MessageRecord | undefined;
          if (msg) {
            setMessages((prev) =>
              prev.some((m) => m.id === msg.id) ? prev : [...prev, msg]
            );
            if (msg.role === "assistant") {
              setStreaming((prev) => {
                if (!p.stream_id || prev?.streamId === p.stream_id) return null;
                return prev;
              });
            }
          }
          break;
        }
        case "tool_call_result": {
          const msgId = p.message_id as number | undefined;
          if (msgId) {
            const toolMsg: MessageRecord = {
              id: msgId,
              session_id: sessionId,
              role: "tool",
              content: String(p.result ?? ""),
              reasoning: "",
              tool_calls: null,
              tool_call_id: String(p.tool_call_id ?? ""),
              tool_name: String(p.tool_name ?? "tool"),
              created_at: ev.created_at ?? new Date().toISOString(),
            };
            setMessages((prev) =>
              prev.some((m) => m.id === msgId) ? prev : [...prev, toolMsg]
            );
          }
          break;
        }
        case "approval_requested": {
          const approval = p.approval as ApprovalRecord | undefined;
          if (approval) {
            setPendingApproval(approval);
          }
          break;
        }
        case "approval_resolved": {
          const approval = p.approval as ApprovalRecord | undefined;
          if (approval) {
            setPendingApproval((prev) =>
              prev?.id === approval.id ? null : prev
            );
          }
          break;
        }
        case "plan_updated": {
          setPlanMarkdown(String(p.plan_markdown ?? ""));
          setPlanVersion(Number(p.plan_version ?? 0));
          break;
        }
        case "command_started": {
          const id = String(p.command_log_id ?? "");
          if (id) {
            const item: CommandLogRecord = {
              id,
              session_id: sessionId,
              approval_id: (p.approval_id as string | null) ?? null,
              command: String(p.command ?? ""),
              workdir: String(p.workdir ?? "."),
              status: "RUNNING",
              exit_code: null,
              output: "",
              llm_output_tail: "",
              is_background: Boolean(p.is_background),
              preview_urls: [],
              started_at: ev.created_at ?? new Date().toISOString(),
              finished_at: null,
            };
            setCommands((prev) =>
              prev.some((c) => c.id === id) ? prev : [item, ...prev]
            );
          }
          break;
        }
        case "command_output": {
          const id = String(p.command_log_id ?? "");
          const text = String(p.text ?? "");
          if (id && text) {
            setCommands((prev) =>
              prev.map((c) =>
                c.id === id ? { ...c, output: c.output + text } : c
              )
            );
          }
          break;
        }
        case "preview_url_detected": {
          const item: PreviewUrlItem = {
            command_log_id: String(p.command_log_id ?? ""),
            port: Number(p.port ?? 0),
            url: String(p.url ?? ""),
            local_url: String(p.local_url ?? ""),
            scheme: String(p.scheme ?? "http"),
            path: String(p.path ?? "/"),
            is_background: Boolean(p.is_background),
            active: Boolean(p.active),
          };
          if (item.port > 0) {
            setPreviews((prev) =>
              prev.some(
                (x) =>
                  x.command_log_id === item.command_log_id &&
                  x.port === item.port
              )
                ? prev
                : [item, ...prev]
            );
            setCommands((prev) =>
              prev.map((c) =>
                c.id === item.command_log_id &&
                !c.preview_urls.some((x) => x.port === item.port)
                  ? { ...c, preview_urls: [...c.preview_urls, item] }
                  : c
              )
            );
            showToast(`プレビューポート :${item.port} を検知しました`);
          }
          break;
        }
        case "command_finished": {
          const id = String(p.command_log_id ?? "");
          if (id) {
            setCommands((prev) =>
              prev.map((c) =>
                c.id === id
                  ? {
                      ...c,
                      status: (p.status as CommandStatus) ?? c.status,
                      exit_code:
                        typeof p.exit_code === "number"
                          ? p.exit_code
                          : c.exit_code,
                      finished_at: ev.created_at ?? new Date().toISOString(),
                      preview_urls: c.preview_urls.map((pr) => ({
                        ...pr,
                        active: false,
                      })),
                    }
                  : c
              )
            );
            setPreviews((prev) =>
              prev.map((pr) =>
                pr.command_log_id === id ? { ...pr, active: false } : pr
              )
            );
          }
          break;
        }
        case "checkpoint_created":
        case "checkpoint_rolled_back": {
          void loadDiff(sessionId);
          break;
        }
        case "error": {
          const message = String(p.message ?? "Unknown error");
          setErrorMessage(message);
          showToast(message);
          break;
        }
        default:
          break;
      }
    },
    [loadDiff, refreshContextStats, showToast]
  );

  const hydrateSession = useCallback(
    async (sessionId: string) => {
      if (streamRef.current) {
        streamRef.current.stop();
        streamRef.current = null;
      }

      setStreaming(null);
      const detail: SessionDetail = await api.getSession(sessionId);
      setActiveSessionId(detail.id);
      if (detail.project_path) {
        const parts = detail.project_path.replace(/[\\/]+$/, "").split(/[\\/]/);
        const basename = parts[parts.length - 1];
        if (basename) setProjectName(basename);
      }
      setState(detail.state);
      setErrorMessage(detail.error_message);
      setPlanMarkdown(detail.plan_markdown);
      setPlanVersion(detail.plan_version);
      setCurrentModel(detail.model_name);
      setCurrentPlanModel(detail.plan_model_name);
      setSessionMaxSteps(detail.max_agent_steps ?? null);
      setLastActiveMode(detail.last_active_mode ?? null);
      setContextSummary(detail.context_summary);
      setMessages(detail.messages);
      setPendingApproval(detail.pending_approval);
      setStoredLastEventId(detail.id, detail.latest_event_id);

      await Promise.all([
        loadDiff(detail.id),
        loadCommandsAndPreviews(detail.id),
        refreshContextStats(detail.id),
      ]);

      const stream = new SessionEventStream({
        sessionId: detail.id,
        initialLastEventId: detail.latest_event_id,
        onEvent: (ev) => handleSSEEvent(detail.id, ev),
        onStatusChange: setSseStatus,
      });
      streamRef.current = stream;
      stream.start();
    },
    [handleSSEEvent, loadCommandsAndPreviews, loadDiff, refreshContextStats]
  );

  // Listen to Service Worker NAVIGATE_SESSION messages from Push notification clicks
  useEffect(() => {
    if (!("serviceWorker" in navigator)) return;
    const onSwMessage = (ev: MessageEvent) => {
      const data = ev.data as { type?: string; sessionId?: string; tab?: string } | null;
      if (!data || data.type !== "NAVIGATE_SESSION") return;
      if (data.tab && VALID_TABS.has(data.tab as TabId)) {
        setActiveTab(data.tab as TabId);
      }
      if (data.sessionId) {
        void hydrateSession(data.sessionId).catch(() => {});
      }
    };
    navigator.serviceWorker.addEventListener("message", onSwMessage);
    return () => navigator.serviceWorker.removeEventListener("message", onSwMessage);
  }, [hydrateSession]);

  useEffect(() => {
    const onBeforeInstall = (e: Event) => {
      e.preventDefault();
      setInstallPrompt(e as BeforeInstallPromptEvent);
    };
    window.addEventListener("beforeinstallprompt", onBeforeInstall);
    return () => window.removeEventListener("beforeinstallprompt", onBeforeInstall);
  }, []);

  useEffect(() => {
    let mounted = true;
    async function init() {
      try {
        const [health, { projList, sessList }] = await Promise.all([
          api.getHealth(),
          refreshProjectsAndSessions(),
        ]);
        if (!mounted) return;
        setProjectName(
          health.project_name || (projList[0]?.name ?? "プロジェクト未登録")
        );
        setSttAvailable(health.stt_available);
        setDefaultMaxAgentSteps(health.default_max_agent_steps ?? 80);
        void refreshPushConfig();

        const overview = new OverviewEventStream(handleOverviewEvent);
        overviewRef.current = overview;
        overview.start();

        const params = new URLSearchParams(window.location.search);
        const paramSession = params.get("session");
        const paramTab = params.get("tab") as TabId | null;
        if (paramTab && VALID_TABS.has(paramTab)) {
          setActiveTab(paramTab);
        }

        if (paramSession && sessList.some((s) => s.id === paramSession)) {
          await hydrateSession(paramSession);
        } else if (sessList.length > 0) {
          await hydrateSession(sessList[0].id);
        } else if (projList.length > 0) {
          const created = await api.createSession("New Session", projList[0].id);
          if (!mounted) return;
          setSessions([created]);
          await hydrateSession(created.id);
        } else {
          void refreshProjectDiscovery();
          setDrawerOpen(true);
        }
      } catch (err) {
        showToast(`初期化エラー: ${(err as Error).message}`);
      }
    }
    void init();
    return () => {
      mounted = false;
      streamRef.current?.stop();
      overviewRef.current?.stop();
    };
  }, [
    handleOverviewEvent,
    hydrateSession,
    refreshProjectDiscovery,
    refreshProjectsAndSessions,
    refreshPushConfig,
    showToast,
  ]);

  const activePreviews = useMemo(
    () => previews.filter((p) => p.active),
    [previews]
  );

  const otherActiveCount = useMemo(
    () =>
      sessions.filter(
        (s) =>
          s.id !== activeSessionId &&
          (s.is_running ||
            s.state === "PLANNING" ||
            s.state === "EXECUTING" ||
            s.state === "WAITING_PLAN_APPROVAL" ||
            s.state === "WAITING_TOOL_APPROVAL")
      ).length,
    [sessions, activeSessionId]
  );

  const handleInstallPwa = async () => {
    if (!installPrompt) return;
    await installPrompt.prompt();
    setInstallPrompt(null);
  };

  const handleOpenSettings = () => {
    setSettingsOpen(true);
    void refreshModels();
    void refreshPushConfig();
    if (activeSessionId) {
      void refreshContextStats(activeSessionId);
    }
  };

  const handleSaveModels = async (modelName: string, planModelName: string) => {
    if (!activeSessionId) return;
    setBusy(true);
    try {
      const updated = await api.updateSessionModels(
        activeSessionId,
        modelName,
        planModelName
      );
      setCurrentModel(updated.model_name);
      setCurrentPlanModel(updated.plan_model_name);
      await refreshProjectsAndSessions();
      showToast("セッションの使用モデルを更新しました");
    } catch (err) {
      showToast(`モデル変更エラー: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const handleSaveMaxSteps = async (maxSteps: number) => {
    if (!activeSessionId) return;
    setBusy(true);
    try {
      const updated = await api.updateSessionSettings(activeSessionId, maxSteps);
      setSessionMaxSteps(updated.max_agent_steps ?? null);
      await refreshProjectsAndSessions();
      showToast(
        maxSteps === 0
          ? "最大ステップ数を既定値に戻しました"
          : `最大ステップ数を ${maxSteps} に更新しました`
      );
    } catch (err) {
      showToast(`上限更新エラー: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const handleResumeSession = async (
    mode: "auto" | "execute" | "plan" = "auto"
  ) => {
    if (!activeSessionId) return;
    setBusy(true);
    try {
      const res = await api.resumeSession(activeSessionId, { mode });
      setLastActiveMode(res.mode);
      showToast(
        res.mode === "execute"
          ? `Execute モードで再開しました（上限: ${res.max_steps}）`
          : `Plan モードで再開しました（上限: ${res.max_steps}）`
      );
    } catch (err) {
      showToast(`再開エラー: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const handleCompressContext = async () => {
    if (!activeSessionId) return;
    setBusy(true);
    try {
      const res = await api.compressContext(activeSessionId);
      if (res.compressed) {
        setContextSummary(res.summary);
        const detail = await api.getSession(activeSessionId);
        setMessages(detail.messages);
        showToast(
          `${res.compressed_count}件を圧縮しました（${res.before_chars} → ${res.after_chars} chars）`
        );
      } else {
        showToast("圧縮対象となる古いメッセージがありません");
      }
      await refreshContextStats(activeSessionId);
    } catch (err) {
      showToast(`圧縮エラー: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const handleSubscribePush = async (sub: PushSubscriptionJSON) => {
    setBusy(true);
    try {
      await api.subscribePush(sub);
      await refreshPushConfig();
      showToast("Web Push 通知を有効化しました");
    } finally {
      setBusy(false);
    }
  };

  const handleUnsubscribePush = async (endpoint: string) => {
    setBusy(true);
    try {
      await api.unsubscribePush(endpoint);
      await refreshPushConfig();
      showToast("Web Push 通知を解除しました");
    } finally {
      setBusy(false);
    }
  };

  const handleTestPush = async () => {
    setBusy(true);
    try {
      const res = await api.sendTestPush();
      showToast(`テスト通知送信: 成功 ${res.sent} / 失敗 ${res.failed}`);
      await refreshPushConfig();
    } catch (err) {
      showToast(`テスト通知エラー: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const handleVoiceLangChange = (lang: string) => {
    setVoiceLang(lang);
    try {
      localStorage.setItem("localpilot:voiceLang", lang);
    } catch {
      // ignore
    }
  };

  const handleSelectSession = async (sessionId: string) => {
    if (!sessionId || sessionId === activeSessionId) return;
    try {
      await hydrateSession(sessionId);
    } catch (err) {
      showToast(`セッション読込エラー: ${(err as Error).message}`);
    }
  };

  const handleCreateSession = async (projectId?: string) => {
    try {
      const targetPid =
        projectId ??
        (activeProjectFilter !== "all" ? activeProjectFilter : undefined) ??
        sessions.find((s) => s.id === activeSessionId)?.project_id ??
        projects[0]?.id;
      if (!targetPid) {
        void refreshProjectDiscovery();
        setDrawerOpen(true);
        showToast("先にプロジェクトを作成または登録してください");
        return;
      }
      const created = await api.createSession("New Session", targetPid);
      await refreshProjectsAndSessions();
      setActiveTab("chat");
      await hydrateSession(created.id);
    } catch (err) {
      showToast(`セッション作成エラー: ${(err as Error).message}`);
    }
  };

  const handleAddProject = async (path: string, name?: string) => {
    setBusy(true);
    try {
      const created = await api.createProject(path, name);
      await Promise.all([refreshProjectsAndSessions(), refreshProjectDiscovery()]);
      setActiveProjectFilter(created.id);
      setProjectName(created.name);
      showToast(`プロジェクトを登録しました: ${created.name}`);
    } catch (err) {
      showToast(`プロジェクト登録エラー: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const handleInitProject = async (
    name: string,
    description: string,
    initGit: boolean,
    startSession: boolean
  ) => {
    setBusy(true);
    try {
      const created = await api.initProject(name, description, initGit);
      await Promise.all([refreshProjectsAndSessions(), refreshProjectDiscovery()]);
      setActiveProjectFilter(created.id);
      setProjectName(created.name);
      showToast(`新規プロジェクトを作成しました: ${created.name}`);
      if (startSession) {
        const sess = await api.createSession("New Session", created.id);
        await refreshProjectsAndSessions();
        setActiveTab("chat");
        await hydrateSession(sess.id);
        setDrawerOpen(false);
      }
    } catch (err) {
      showToast(`新規プロジェクト作成エラー: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const handleCloneProject = async (url: string, name?: string) => {
    setBusy(true);
    try {
      const created = await api.cloneProject(url, name);
      await Promise.all([refreshProjectsAndSessions(), refreshProjectDiscovery()]);
      setActiveProjectFilter(created.id);
      setProjectName(created.name);
      showToast(`リポジトリをクローンしました: ${created.name}`);
    } catch (err) {
      showToast(`クローンエラー: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const syncAfterProjectRemoved = async (
    removedProjectId: string | null,
    toastMessage: string
  ) => {
    if (removedProjectId && activeProjectFilter === removedProjectId) {
      setActiveProjectFilter("all");
    }
    const [{ projList, sessList }] = await Promise.all([
      refreshProjectsAndSessions(),
      refreshProjectDiscovery(),
    ]);
    if (projList.length === 0) {
      streamRef.current?.stop();
      streamRef.current = null;
      setActiveSessionId(null);
      setMessages([]);
      setStreaming(null);
      setPendingApproval(null);
      setPlanMarkdown("");
      setPlanVersion(0);
      setDiff(null);
      setCommands([]);
      setPreviews([]);
      setContextSummary("");
      setContextStats(null);
      setProjectName("プロジェクト未登録");
    } else if (
      activeSessionId &&
      !sessList.some((s) => s.id === activeSessionId)
    ) {
      if (sessList.length > 0) {
        await hydrateSession(sessList[0].id);
      } else {
        streamRef.current?.stop();
        streamRef.current = null;
        setActiveSessionId(null);
        setProjectName(projList[0].name);
      }
    }
    showToast(toastMessage);
  };

  const handleDeleteProject = async (
    projectId: string,
    deleteFiles = false,
    confirmName?: string
  ) => {
    setBusy(true);
    try {
      await api.deleteProject(projectId, { deleteFiles, confirmName });
      await syncAfterProjectRemoved(
        projectId,
        deleteFiles
          ? "プロジェクトとディレクトリを削除しました"
          : "プロジェクト登録を解除しました"
      );
    } catch (err) {
      showToast(`プロジェクト削除エラー: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteDirectory = async (name: string, confirmName: string) => {
    setBusy(true);
    try {
      const res = await api.deleteProjectDirectory(name, confirmName);
      await syncAfterProjectRemoved(
        res.unregistered_project_id,
        `ディレクトリを削除しました: ${res.name}`
      );
    } catch (err) {
      showToast(`ディレクトリ削除エラー: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteSession = async (sessionId: string) => {
    setBusy(true);
    try {
      await api.deleteSession(sessionId);
      const { projList, sessList } = await refreshProjectsAndSessions();
      if (sessionId === activeSessionId) {
        if (sessList.length > 0) {
          await hydrateSession(sessList[0].id);
        } else if (projList.length > 0) {
          const created = await api.createSession("New Session", projList[0].id);
          await refreshProjectsAndSessions();
          await hydrateSession(created.id);
        } else {
          streamRef.current?.stop();
          streamRef.current = null;
          setActiveSessionId(null);
          setMessages([]);
          setProjectName("プロジェクト未登録");
        }
      }
      showToast("セッションを削除しました");
    } catch (err) {
      showToast(`セッション削除エラー: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const handleSendMessage = async (content: string) => {
    if (!activeSessionId) return;
    setBusy(true);
    try {
      await api.sendMessage(activeSessionId, content);
    } catch (err) {
      showToast(`送信エラー: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const handleCancel = async (sessionId?: string) => {
    const targetId = sessionId ?? activeSessionId;
    if (!targetId) return;
    setBusy(true);
    try {
      await api.cancelSession(targetId);
      showToast("エージェントを停止しました");
    } catch (err) {
      showToast(`停止エラー: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const handleApprovePlan = async () => {
    if (!activeSessionId) return;
    setBusy(true);
    try {
      await api.approvePlan(activeSessionId);
      setActiveTab("chat");
    } catch (err) {
      showToast(`計画承認エラー: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const handleDecideApproval = async (
    approvalId: string,
    decision: "approve" | "reject",
    reason?: string
  ) => {
    if (!activeSessionId) return;
    setBusy(true);
    try {
      await api.decideApproval(activeSessionId, approvalId, decision, reason);
    } catch (err) {
      showToast(`承認処理エラー: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const handleRollback = async (checkpointId: string) => {
    if (!activeSessionId) return;
    setBusy(true);
    try {
      const res = await api.rollbackCheckpoint(activeSessionId, checkpointId);
      setDiff(res.diff);
      showToast(
        `ロールバック完了（復元: ${res.restored_files} / 削除: ${res.removed_files}）`
      );
    } catch (err) {
      showToast(`ロールバックエラー: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const handleStopCommand = async (commandLogId: string) => {
    if (!activeSessionId) return;
    setBusy(true);
    try {
      await api.stopCommand(activeSessionId, commandLogId);
      await loadCommandsAndPreviews(activeSessionId);
      showToast("バックグラウンドサーバーを停止しました");
    } catch (err) {
      showToast(`停止エラー: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="app-shell">
      <HeaderBar
        sessions={sessions}
        activeSessionId={activeSessionId}
        state={state}
        sseStatus={sseStatus}
        projectName={projectName}
        otherActiveCount={otherActiveCount}
        canInstallPwa={installPrompt !== null}
        onInstallPwa={() => void handleInstallPwa()}
        onOpenDrawer={() => {
          void Promise.all([
            refreshProjectsAndSessions(),
            refreshProjectDiscovery(),
          ]);
          setDrawerOpen(true);
        }}
        onOpenSettings={handleOpenSettings}
        onSelectSession={(id) => void handleSelectSession(id)}
        onCreateSession={() => void handleCreateSession()}
        onCancel={() => void handleCancel()}
      />

      <TabBar
        activeTab={activeTab}
        onSelectTab={(tab) => {
          setActiveTab(tab);
          if (tab === "diff" && activeSessionId) void loadDiff(activeSessionId);
          if (tab === "terminal" && activeSessionId)
            void loadCommandsAndPreviews(activeSessionId);
        }}
        state={state}
        hasPendingApproval={pendingApproval !== null}
        diffCount={diff?.total_files ?? 0}
        commandCount={commands.length}
      />

      <main className="main-content">
        {activeTab === "chat" && (
          <ChatTab
            messages={messages}
            streaming={streaming}
            state={state}
            errorMessage={errorMessage}
            contextSummary={contextSummary}
            pendingApproval={pendingApproval}
            activePreviews={activePreviews}
            voiceLang={voiceLang}
            sttAvailable={sttAvailable}
            hasProjects={projects.length > 0}
            canResumeExecute={Boolean(planMarkdown.trim()) && lastActiveMode === "execute"}
            effectiveMaxSteps={sessionMaxSteps ?? defaultMaxAgentSteps}
            busy={busy}
            onSendMessage={handleSendMessage}
            onResumeSession={handleResumeSession}
            onDecideApproval={handleDecideApproval}
            onStopPreview={handleStopCommand}
            onCopyUrl={(url) => showToast(`コピーしました: ${url}`)}
            onToast={showToast}
            onOpenPlanTab={() => setActiveTab("plan")}
            onOpenWorkspaceDrawer={() => {
              void Promise.all([
                refreshProjectsAndSessions(),
                refreshProjectDiscovery(),
              ]);
              setDrawerOpen(true);
            }}
            onOpenSettings={handleOpenSettings}
          />
        )}

        {activeTab === "plan" && (
          <PlanTab
            planMarkdown={planMarkdown}
            planVersion={planVersion}
            state={state}
            busy={busy}
            onApprovePlan={handleApprovePlan}
          />
        )}

        {activeTab === "diff" && (
          <DiffTab
            diff={diff}
            state={state}
            loading={diffLoading}
            busy={busy}
            onRefresh={() =>
              activeSessionId ? loadDiff(activeSessionId) : Promise.resolve()
            }
            onLoadCheckpointDiff={(cpId) =>
              activeSessionId
                ? api.getCheckpointDiff(activeSessionId, cpId)
                : Promise.reject(new Error("No active session"))
            }
            onRollback={handleRollback}
          />
        )}

        {activeTab === "terminal" && (
          <TerminalTab
            commands={commands}
            previews={previews}
            loading={commandsLoading}
            busy={busy}
            onRefresh={() =>
              activeSessionId
                ? loadCommandsAndPreviews(activeSessionId)
                : Promise.resolve()
            }
            onStopCommand={handleStopCommand}
            onCopyUrl={(url) => showToast(`コピーしました: ${url}`)}
          />
        )}
      </main>

      <WorkspaceDrawer
        open={drawerOpen}
        projects={projects}
        sessions={sessions}
        discovery={projectDiscovery}
        activeProjectId={activeProjectFilter}
        activeSessionId={activeSessionId}
        busy={busy}
        onClose={() => setDrawerOpen(false)}
        onSelectProjectFilter={setActiveProjectFilter}
        onRefreshDiscovery={refreshProjectDiscovery}
        onAddProject={handleAddProject}
        onInitProject={handleInitProject}
        onCloneProject={handleCloneProject}
        onDeleteProject={handleDeleteProject}
        onDeleteDirectory={handleDeleteDirectory}
        onSelectSession={handleSelectSession}
        onCreateSession={handleCreateSession}
        onCancelSession={handleCancel}
        onDeleteSession={handleDeleteSession}
      />

      <SettingsModal
        open={settingsOpen}
        sessionId={activeSessionId}
        currentModel={currentModel}
        currentPlanModel={currentPlanModel}
        currentMaxSteps={sessionMaxSteps}
        defaultMaxAgentSteps={defaultMaxAgentSteps}
        modelsInfo={modelsInfo}
        contextStats={contextStats}
        pushConfig={pushConfig}
        voiceLang={voiceLang}
        busy={busy}
        onClose={() => setSettingsOpen(false)}
        onRefreshModels={refreshModels}
        onSaveModels={handleSaveModels}
        onSaveMaxSteps={handleSaveMaxSteps}
        onRefreshContext={() =>
          activeSessionId ? refreshContextStats(activeSessionId) : Promise.resolve()
        }
        onCompressContext={handleCompressContext}
        onSubscribePush={handleSubscribePush}
        onUnsubscribePush={handleUnsubscribePush}
        onTestPush={handleTestPush}
        onVoiceLangChange={handleVoiceLangChange}
        onToast={showToast}
      />

      {toast && (
        <div className="toast" role="status">
          {toast}
        </div>
      )}
    </div>
  );
}

export default App;
