import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api/client";
import { SessionEventStream, setStoredLastEventId } from "./api/sse";
import { ChatTab } from "./components/ChatTab";
import { DiffTab } from "./components/DiffTab";
import { HeaderBar } from "./components/HeaderBar";
import { PlanTab } from "./components/PlanTab";
import { TabBar } from "./components/TabBar";
import { TerminalTab } from "./components/TerminalTab";
import type {
  ApprovalRecord,
  CommandLogRecord,
  CommandStatus,
  DiffResponse,
  MessageRecord,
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

export function App() {
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [projectName, setProjectName] = useState("");
  const [activeTab, setActiveTab] = useState<TabId>("chat");

  const [state, setState] = useState<SessionState>("IDLE");
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [planMarkdown, setPlanMarkdown] = useState("");
  const [planVersion, setPlanVersion] = useState(0);
  const [messages, setMessages] = useState<MessageRecord[]>([]);
  const [pendingApproval, setPendingApproval] = useState<ApprovalRecord | null>(null);
  const [streaming, setStreaming] = useState<StreamingBuffer | null>(null);

  const [diff, setDiff] = useState<DiffResponse | null>(null);
  const [diffLoading, setDiffLoading] = useState(false);
  const [commands, setCommands] = useState<CommandLogRecord[]>([]);
  const [commandsLoading, setCommandsLoading] = useState(false);

  const [sseStatus, setSseStatus] = useState<SSEConnectionStatus>("disconnected");
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<string | null>(null);

  const streamRef = useRef<SessionEventStream | null>(null);

  const showToast = useCallback((msg: string) => {
    setToast(msg);
    window.setTimeout(() => {
      setToast((prev) => (prev === msg ? null : prev));
    }, 3000);
  }, []);

  const loadDiff = useCallback(async (sessionId: string) => {
    setDiffLoading(true);
    try {
      const data = await api.getDiff(sessionId);
      setDiff(data);
    } catch (err) {
      showToast(`Diff取得エラー: ${(err as Error).message}`);
    } finally {
      setDiffLoading(false);
    }
  }, [showToast]);

  const loadCommands = useCallback(async (sessionId: string) => {
    setCommandsLoading(true);
    try {
      const data = await api.listCommands(sessionId);
      setCommands(data);
    } catch (err) {
      showToast(`ログ取得エラー: ${(err as Error).message}`);
    } finally {
      setCommandsLoading(false);
    }
  }, [showToast]);

  const handleSSEEvent = useCallback(
    (sessionId: string, ev: SSEEventEnvelope) => {
      const p = ev.payload;

      switch (ev.type) {
        case "state_changed": {
          const next = p.state as SessionState;
          setState(next);
          setErrorMessage((p.error_message as string | null) ?? null);
          setSessions((prev) =>
            prev.map((s) =>
              s.id === sessionId
                ? {
                    ...s,
                    state: next,
                    error_message: (p.error_message as string | null) ?? null,
                  }
                : s
            )
          );
          break;
        }
        case "session_updated": {
          const title = p.title as string | undefined;
          if (title) {
            setSessions((prev) =>
              prev.map((s) => (s.id === sessionId ? { ...s, title } : s))
            );
          }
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
                    }
                  : c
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
    [loadDiff, showToast]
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
      setMessages(detail.messages);
      setPendingApproval(detail.pending_approval);
      setStoredLastEventId(detail.id, detail.latest_event_id);

      await Promise.all([loadDiff(detail.id), loadCommands(detail.id)]);

      const stream = new SessionEventStream({
        sessionId: detail.id,
        initialLastEventId: detail.latest_event_id,
        onEvent: (ev) => handleSSEEvent(detail.id, ev),
        onStatusChange: setSseStatus,
      });
      streamRef.current = stream;
      stream.start();
    },
    [handleSSEEvent, loadCommands, loadDiff]
  );

  useEffect(() => {
    let mounted = true;
    async function init() {
      try {
        const [health, list] = await Promise.all([
          api.getHealth(),
          api.listSessions(),
        ]);
        if (!mounted) return;
        setProjectName(health.project_name);

        if (list.length > 0) {
          setSessions(list);
          await hydrateSession(list[0].id);
        } else {
          const created = await api.createSession("New Session");
          if (!mounted) return;
          setSessions([created]);
          await hydrateSession(created.id);
        }
      } catch (err) {
        showToast(`初期化エラー: ${(err as Error).message}`);
      }
    }
    void init();
    return () => {
      mounted = false;
      streamRef.current?.stop();
    };
  }, [hydrateSession, showToast]);

  const handleSelectSession = async (sessionId: string) => {
    if (!sessionId || sessionId === activeSessionId) return;
    try {
      await hydrateSession(sessionId);
    } catch (err) {
      showToast(`セッション読込エラー: ${(err as Error).message}`);
    }
  };

  const handleCreateSession = async () => {
    try {
      const created = await api.createSession("New Session");
      setSessions((prev) => [created, ...prev]);
      setActiveTab("chat");
      await hydrateSession(created.id);
    } catch (err) {
      showToast(`セッション作成エラー: ${(err as Error).message}`);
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

  const handleCancel = async () => {
    if (!activeSessionId) return;
    setBusy(true);
    try {
      await api.cancelSession(activeSessionId);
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

  return (
    <div className="app-shell">
      <HeaderBar
        sessions={sessions}
        activeSessionId={activeSessionId}
        state={state}
        sseStatus={sseStatus}
        projectName={projectName}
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
            void loadCommands(activeSessionId);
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
            pendingApproval={pendingApproval}
            busy={busy}
            onSendMessage={handleSendMessage}
            onDecideApproval={handleDecideApproval}
            onOpenPlanTab={() => setActiveTab("plan")}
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
            onRollback={handleRollback}
          />
        )}

        {activeTab === "terminal" && (
          <TerminalTab
            commands={commands}
            loading={commandsLoading}
            onRefresh={() =>
              activeSessionId
                ? loadCommands(activeSessionId)
                : Promise.resolve()
            }
          />
        )}
      </main>

      {toast && (
        <div className="toast" role="status">
          {toast}
        </div>
      )}
    </div>
  );
}

export default App;
