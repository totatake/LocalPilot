import { useCallback, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  AlertCircle,
  ChevronRight,
  Mic,
  MicOff,
  Minimize2,
  Play,
  Send,
  SlidersHorizontal,
  Wrench,
} from "lucide-react";
import { useVoiceInput } from "../hooks/useVoiceInput";
import type {
  ApprovalRecord,
  MessageRecord,
  PreviewUrlItem,
  SessionState,
} from "../types";
import { ApprovalCard } from "./ApprovalCard";
import { PreviewCard } from "./PreviewCard";

interface StreamingBuffer {
  streamId: string;
  content: string;
  reasoning: string;
}

interface ChatTabProps {
  messages: MessageRecord[];
  streaming: StreamingBuffer | null;
  state: SessionState;
  errorMessage: string | null;
  contextSummary: string;
  pendingApproval: ApprovalRecord | null;
  activePreviews: PreviewUrlItem[];
  voiceLang: string;
  sttAvailable: boolean;
  hasProjects?: boolean;
  canResumeExecute?: boolean;
  effectiveMaxSteps?: number;
  busy: boolean;
  onSendMessage: (content: string) => Promise<void>;
  onResumeSession?: (mode: "auto" | "execute" | "plan") => Promise<void>;
  onDecideApproval: (
    approvalId: string,
    decision: "approve" | "reject",
    reason?: string
  ) => Promise<void>;
  onStopPreview: (commandLogId: string) => Promise<void>;
  onCopyUrl: (url: string) => void;
  onToast: (msg: string) => void;
  onOpenPlanTab: () => void;
  onOpenWorkspaceDrawer?: () => void;
  onOpenSettings?: () => void;
}

export function ChatTab({
  messages,
  streaming,
  state,
  errorMessage,
  contextSummary,
  pendingApproval,
  activePreviews,
  voiceLang,
  sttAvailable,
  hasProjects = true,
  canResumeExecute = false,
  effectiveMaxSteps = 80,
  busy,
  onSendMessage,
  onResumeSession,
  onDecideApproval,
  onStopPreview,
  onCopyUrl,
  onToast,
  onOpenPlanTab,
  onOpenWorkspaceDrawer,
  onOpenSettings,
}: ChatTabProps) {
  const [input, setInput] = useState("");
  const endRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

  const adjustTextareaHeight = useCallback(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    const vpHeight = window.visualViewport?.height ?? window.innerHeight;
    const maxH = Math.min(160, Math.max(88, Math.floor(vpHeight * 0.34)));
    el.style.height = `${Math.min(el.scrollHeight, maxH)}px`;
    el.style.overflowY = el.scrollHeight > maxH ? "auto" : "hidden";
  }, []);

  useEffect(() => {
    adjustTextareaHeight();
  }, [input, adjustTextareaHeight]);

  useEffect(() => {
    const vv = window.visualViewport;
    if (!vv) return;
    const onResize = () => adjustTextareaHeight();
    vv.addEventListener("resize", onResize);
    return () => vv.removeEventListener("resize", onResize);
  }, [adjustTextareaHeight]);

  const handleTranscript = useCallback((text: string) => {
    setInput((prev) => (prev ? `${prev} ${text}` : text));
  }, []);

  const voice = useVoiceInput({
    lang: voiceLang,
    sttAvailable,
    onTranscript: handleTranscript,
    onError: onToast,
  });

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages.length, streaming?.content, pendingApproval?.id, activePreviews.length]);

  const canSend =
    hasProjects &&
    (state === "IDLE" ||
      state === "WAITING_PLAN_APPROVAL" ||
      state === "COMPLETED" ||
      state === "ERROR");

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = input.trim();
    if (!trimmed || !canSend || busy) return;
    if (voice.listening) voice.stop();
    setInput("");
    await onSendMessage(trimmed);
  };

  return (
    <div className="chat-layout">
      <div className="chat-scroll">
        {contextSummary.trim() && (
          <details className="summary-banner">
            <summary>
              <Minimize2 size={13} />
              <span>圧縮された過去の会話サマリーあり</span>
            </summary>
            <pre className="thinking-text">{contextSummary}</pre>
          </details>
        )}

        {!hasProjects ? (
          <div className="empty-state">
            <p className="empty-title">開発対象プロジェクトを追加してください</p>
            <p className="empty-desc">
              まだプロジェクトが登録されていません。ベースディレクトリ配下に新規リポジトリを作成するか、既存フォルダ／GitHub リポジトリを追加すると開発を開始できます。
            </p>
            {onOpenWorkspaceDrawer && (
              <button
                type="button"
                className="btn btn-primary"
                onClick={onOpenWorkspaceDrawer}
              >
                プロジェクトを作成 / 選択
              </button>
            )}
          </div>
        ) : messages.length === 0 && !streaming ? (
          <div className="empty-state">
            <p className="empty-title">LocalPilot 準備完了</p>
            <p className="empty-desc">
              修正したい内容や機能追加の指示を送信（またはマイクで音声入力）すると、
              まず読み取り専用の Plan モードで調査し、計画書を作成します。
            </p>
          </div>
        ) : null}

        {messages.map((msg) => {
          if (msg.role === "user") {
            return (
              <div key={msg.id} className="msg msg-user">
                <div className="msg-bubble user-bubble">{msg.content}</div>
              </div>
            );
          }

          if (msg.role === "tool") {
            return (
              <details key={msg.id} className={`tool-pill ${msg.is_compressed ? "compressed-pill" : ""}`}>
                <summary>
                  <Wrench size={13} />
                  <span className="tool-name">{msg.tool_name ?? "tool"}</span>
                  {msg.is_compressed && <span className="mini-tag">圧縮済</span>}
                  <span className="tool-preview">
                    {msg.content.split("\n")[0].slice(0, 48)}
                  </span>
                </summary>
                <pre className="tool-output">{msg.content}</pre>
              </details>
            );
          }

          return (
            <div key={msg.id} className="msg msg-assistant">
              {msg.reasoning && (
                <details className="thinking-box">
                  <summary>思考プロセス</summary>
                  <pre className="thinking-text">{msg.reasoning}</pre>
                </details>
              )}
              {msg.content && (
                <div className="markdown-body assistant-bubble">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>
                    {msg.content}
                  </ReactMarkdown>
                </div>
              )}
              {msg.tool_calls && msg.tool_calls.length > 0 && (
                <div className="tool-call-list">
                  {msg.tool_calls.map((tc) => (
                    <div key={tc.id} className="tool-call-chip">
                      <Wrench size={12} />
                      <span>{tc.function.name}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          );
        })}

        {streaming && (streaming.reasoning || streaming.content) && (
          <div className="msg msg-assistant streaming">
            {streaming.reasoning && (
              <details className="thinking-box" open>
                <summary>思考中...</summary>
                <pre className="thinking-text">{streaming.reasoning}</pre>
              </details>
            )}
            {streaming.content && (
              <div className="markdown-body assistant-bubble">
                <ReactMarkdown remarkPlugins={[remarkGfm]}>
                  {streaming.content}
                </ReactMarkdown>
                <span className="cursor-blink" />
              </div>
            )}
          </div>
        )}

        {(state === "PLANNING" || state === "EXECUTING") &&
          (!streaming || (!streaming.content && !streaming.reasoning)) && (
            <div className="status-inline">
              <span className="spinner" />
              <span>
                {state === "PLANNING"
                  ? "Planモードで調査・計画中..."
                  : "Executeモードで実行中..."}
              </span>
            </div>
          )}

        {activePreviews.length > 0 && (
          <div className="chat-preview-list">
            {activePreviews.map((item) => (
              <PreviewCard
                key={`${item.command_log_id}-${item.port}`}
                item={item}
                busy={busy}
                onCopy={onCopyUrl}
                onStop={(id) => void onStopPreview(id)}
              />
            ))}
          </div>
        )}

        {pendingApproval && (
          <ApprovalCard
            approval={pendingApproval}
            busy={busy}
            onDecision={(decision, reason) =>
              onDecideApproval(pendingApproval.id, decision, reason)
            }
          />
        )}

        {state === "WAITING_PLAN_APPROVAL" && (
          <button
            type="button"
            className="plan-ready-banner"
            onClick={onOpenPlanTab}
          >
            <div>
              <strong>計画が作成されました</strong>
              <p>Plan / Tasks タブで内容を確認・承認してください。</p>
            </div>
            <ChevronRight size={20} />
          </button>
        )}

        {state === "ERROR" && (
          <div className="error-banner" role="alert">
            <div className="error-banner-row">
              <AlertCircle size={16} />
              <span>{errorMessage || "エラーが発生しました。"}</span>
            </div>
            {(onResumeSession ||
              (onOpenSettings &&
                Boolean(
                  errorMessage &&
                    errorMessage.includes("Exceeded maximum agent steps")
                ))) && (
              <div className="error-banner-actions">
                {onResumeSession && (
                  <button
                    type="button"
                    className="btn btn-sm btn-primary"
                    disabled={busy}
                    onClick={() =>
                      void onResumeSession(canResumeExecute ? "execute" : "plan")
                    }
                  >
                    <Play size={14} />
                    <span>
                      {canResumeExecute
                        ? "続きを実行（Execute 再開）"
                        : "調査・計画を再開（Plan 再開）"}
                    </span>
                  </button>
                )}
                {onOpenSettings &&
                  Boolean(
                    errorMessage &&
                      errorMessage.includes("Exceeded maximum agent steps")
                  ) && (
                    <button
                      type="button"
                      className="btn btn-sm btn-ghost"
                      disabled={busy}
                      onClick={onOpenSettings}
                    >
                      <SlidersHorizontal size={13} />
                      <span>上限を変更 ({effectiveMaxSteps})</span>
                    </button>
                  )}
              </div>
            )}
          </div>
        )}

        <div ref={endRef} />
      </div>

      {voice.listening && (
        <div className="voice-interim-bar">
          <span className="voice-dot" />
          <span>{voice.interimText || "音声を聞き取っています..."}</span>
        </div>
      )}

      <form className="composer" onSubmit={handleSubmit}>
        <button
          type="button"
          className={`mic-btn ${voice.listening ? "listening" : ""}`}
          disabled={!canSend || busy || !voice.isSupported}
          onClick={() => void voice.toggle()}
          title={voice.isSupported ? "音声入力" : "この環境では音声入力非対応"}
          aria-label={voice.listening ? "Stop voice input" : "Start voice input"}
        >
          {voice.listening ? <MicOff size={18} /> : <Mic size={18} />}
        </button>

        <textarea
          ref={textareaRef}
          className="composer-input"
          rows={1}
          placeholder={
            !hasProjects
              ? "先にプロジェクトを作成または選択してください..."
              : canSend
                ? state === "WAITING_PLAN_APPROVAL"
                  ? "計画の修正指示を入力..."
                  : "実装したい内容や修正依頼を入力..."
                : "処理中または承認待ちです..."
          }
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onFocus={() => {
            adjustTextareaHeight();
            window.setTimeout(() => {
              endRef.current?.scrollIntoView({ block: "end" });
            }, 180);
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && (e.ctrlKey || e.metaKey)) {
              e.preventDefault();
              void handleSubmit(e);
            }
          }}
          disabled={!canSend || busy}
        />
        <button
          type="submit"
          className="send-btn"
          disabled={!canSend || busy || !input.trim()}
          aria-label="Send message"
        >
          <Send size={18} />
        </button>
      </form>
    </div>
  );
}
