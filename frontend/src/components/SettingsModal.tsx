import { useEffect, useState } from "react";
import {
  Bell,
  BellOff,
  Cpu,
  Gauge,
  Minimize2,
  RefreshCw,
  Send,
  X,
} from "lucide-react";
import type {
  ContextStatsResponse,
  ModelsListResponse,
  PushConfigResponse,
} from "../types";

function urlBase64ToUint8Array(base64String: string): ArrayBuffer {
  const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
  const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
  const raw = window.atob(base64);
  const bytes = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) {
    bytes[i] = raw.charCodeAt(i);
  }
  return bytes.buffer;
}

interface SettingsModalProps {
  open: boolean;
  sessionId: string | null;
  currentModel: string;
  currentPlanModel: string | null;
  currentMaxSteps: number | null;
  defaultMaxAgentSteps: number;
  modelsInfo: ModelsListResponse | null;
  contextStats: ContextStatsResponse | null;
  pushConfig: PushConfigResponse | null;
  voiceLang: string;
  busy: boolean;
  onClose: () => void;
  onRefreshModels: () => Promise<void>;
  onSaveModels: (modelName: string, planModelName: string) => Promise<void>;
  onSaveMaxSteps: (maxSteps: number) => Promise<void>;
  onRefreshContext: () => Promise<void>;
  onCompressContext: () => Promise<void>;
  onSubscribePush: (sub: PushSubscriptionJSON) => Promise<void>;
  onUnsubscribePush: (endpoint: string) => Promise<void>;
  onTestPush: () => Promise<void>;
  onVoiceLangChange: (lang: string) => void;
  onToast: (msg: string) => void;
}

export function SettingsModal({
  open,
  sessionId,
  currentModel,
  currentPlanModel,
  currentMaxSteps,
  defaultMaxAgentSteps,
  modelsInfo,
  contextStats,
  pushConfig,
  voiceLang,
  busy,
  onClose,
  onRefreshModels,
  onSaveModels,
  onSaveMaxSteps,
  onRefreshContext,
  onCompressContext,
  onSubscribePush,
  onUnsubscribePush,
  onTestPush,
  onVoiceLangChange,
  onToast,
}: SettingsModalProps) {
  const [execModel, setExecModel] = useState(currentModel);
  const [planModel, setPlanModel] = useState(currentPlanModel ?? "");
  const [maxStepsInput, setMaxStepsInput] = useState(
    currentMaxSteps !== null ? String(currentMaxSteps) : ""
  );
  const [pushSubscribed, setPushSubscribed] = useState(false);
  const [loadingModels, setLoadingModels] = useState(false);

  useEffect(() => {
    setExecModel(currentModel);
    setPlanModel(currentPlanModel ?? "");
  }, [currentModel, currentPlanModel, open]);

  useEffect(() => {
    setMaxStepsInput(currentMaxSteps !== null ? String(currentMaxSteps) : "");
  }, [currentMaxSteps, open]);

  useEffect(() => {
    if (!open) return;
    if ("serviceWorker" in navigator && "PushManager" in window) {
      void navigator.serviceWorker.ready
        .then((reg) => reg.pushManager.getSubscription())
        .then((sub) => setPushSubscribed(Boolean(sub)))
        .catch(() => setPushSubscribed(false));
    }
  }, [open]);

  if (!open) return null;

  const modelOptions = modelsInfo?.models ?? [];
  const ratio =
    contextStats && contextStats.threshold_chars > 0
      ? Math.min(100, Math.round((contextStats.estimated_chars / contextStats.threshold_chars) * 100))
      : 0;

  const pushSupported =
    typeof window !== "undefined" &&
    "serviceWorker" in navigator &&
    "PushManager" in window &&
    "Notification" in window;

  const handleRefreshModelsClick = async () => {
    setLoadingModels(true);
    try {
      await onRefreshModels();
    } finally {
      setLoadingModels(false);
    }
  };

  const handleSaveMaxStepsClick = async () => {
    const trimmed = maxStepsInput.trim();
    if (!trimmed) {
      await onSaveMaxSteps(0);
      return;
    }
    const parsed = Number(trimmed);
    if (!Number.isInteger(parsed) || parsed < 1 || parsed > 500) {
      onToast("最大ステップ数は 1〜500 の整数（または空欄＝既定値）で指定してください。");
      return;
    }
    await onSaveMaxSteps(parsed);
  };

  const handleEnablePush = async () => {
    if (!pushSupported) {
      onToast("このブラウザでは Web Push 通知が利用できません（HTTPS が必要です）。");
      return;
    }
    if (!pushConfig?.vapid_public_key) {
      onToast("VAPID 公開鍵が取得できていません。");
      return;
    }
    try {
      const perm = await Notification.requestPermission();
      if (perm !== "granted") {
        onToast("通知の許可が得られませんでした。");
        return;
      }
      const reg = await navigator.serviceWorker.ready;
      const existing = await reg.pushManager.getSubscription();
      const sub =
        existing ??
        (await reg.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: urlBase64ToUint8Array(pushConfig.vapid_public_key),
        }));
      await onSubscribePush(sub.toJSON());
      setPushSubscribed(true);
    } catch (err) {
      onToast(`通知登録エラー: ${(err as Error).message}`);
    }
  };

  const handleDisablePush = async () => {
    if (!pushSupported) return;
    try {
      const reg = await navigator.serviceWorker.ready;
      const sub = await reg.pushManager.getSubscription();
      if (sub) {
        await onUnsubscribePush(sub.endpoint);
        await sub.unsubscribe();
      }
      setPushSubscribed(false);
    } catch (err) {
      onToast(`通知解除エラー: ${(err as Error).message}`);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose} role="dialog" aria-modal="true">
      <div className="modal-sheet" onClick={(e) => e.stopPropagation()}>
        <div className="drawer-header">
          <span className="drawer-title">設定（モデル・上限・圧縮・通知）</span>
          <button
            type="button"
            className="icon-btn compact"
            onClick={onClose}
            aria-label="Close settings"
          >
            <X size={16} />
          </button>
        </div>

        <div className="drawer-scroll">
          {/* 1. Dynamic Model Switching */}
          <section className="settings-card">
            <div className="settings-card-header">
              <span className="settings-title">
                <Cpu size={15} />
                <span>モデル切り替え（Strata）</span>
              </span>
              <button
                type="button"
                className="icon-btn compact"
                disabled={loadingModels}
                onClick={() => void handleRefreshModelsClick()}
                title="Strataからモデル一覧を再取得"
                aria-label="Refresh models"
              >
                <RefreshCw size={14} className={loadingModels ? "spin" : ""} />
              </button>
            </div>

            {modelsInfo && !modelsInfo.strata_reachable && (
              <p className="settings-hint warn-text">
                Strata /v1/models に未接続のため、設定済み候補を表示しています。
              </p>
            )}

            <label className="field-label">
              <span>Execute モード用モデル</span>
              <input
                type="text"
                list="lp-model-options"
                className="text-input"
                value={execModel}
                onChange={(e) => setExecModel(e.target.value)}
                placeholder="例: qwen2.5-coder-32b-instruct"
                disabled={busy || !sessionId}
              />
            </label>

            <label className="field-label">
              <span>Plan モード用モデル（空欄＝Executeと共通）</span>
              <input
                type="text"
                list="lp-model-options"
                className="text-input"
                value={planModel}
                onChange={(e) => setPlanModel(e.target.value)}
                placeholder="空欄で共通"
                disabled={busy || !sessionId}
              />
            </label>

            <datalist id="lp-model-options">
              {modelOptions.map((m) => (
                <option key={m.id} value={m.id} />
              ))}
            </datalist>

            <button
              type="button"
              className="btn btn-sm btn-primary full-width"
              disabled={busy || !sessionId || !execModel.trim()}
              onClick={() => void onSaveModels(execModel.trim(), planModel.trim())}
            >
              このセッションに適用
            </button>
          </section>

          {/* 2. Agent Execution Limit (Max Steps) */}
          <section className="settings-card">
            <div className="settings-card-header">
              <span className="settings-title">
                <Gauge size={15} />
                <span>エージェント実行上限（最大ステップ数）</span>
              </span>
              <span className="meta-pill">
                実効: {currentMaxSteps ?? defaultMaxAgentSteps}
              </span>
            </div>

            <p className="settings-hint">
              1 回の実行ループで許容するツール呼び出し回数（空欄＝サーバー既定値{" "}
              <strong>{defaultMaxAgentSteps}</strong>）。
            </p>

            <label className="field-label">
              <span>最大ステップ数（1〜500 / 空欄＝既定値）</span>
              <input
                type="number"
                min={1}
                max={500}
                step={1}
                className="text-input"
                value={maxStepsInput}
                onChange={(e) => setMaxStepsInput(e.target.value)}
                placeholder={`既定: ${defaultMaxAgentSteps}`}
                disabled={busy || !sessionId}
              />
            </label>

            <div className="preset-chips">
              {[30, 80, 150].map((val) => (
                <button
                  key={val}
                  type="button"
                  className="preset-chip"
                  disabled={busy || !sessionId}
                  onClick={() => setMaxStepsInput(String(val))}
                >
                  {val}
                </button>
              ))}
              <button
                type="button"
                className="preset-chip"
                disabled={busy || !sessionId}
                onClick={() => setMaxStepsInput("")}
              >
                既定
              </button>
            </div>

            <button
              type="button"
              className="btn btn-sm btn-primary full-width"
              disabled={busy || !sessionId}
              onClick={() => void handleSaveMaxStepsClick()}
            >
              このセッションに適用
            </button>
          </section>

          {/* 3. Context Auto-Compression */}
          <section className="settings-card">
            <div className="settings-card-header">
              <span className="settings-title">
                <Minimize2 size={15} />
                <span>コンテキスト自動圧縮</span>
              </span>
              <button
                type="button"
                className="icon-btn compact"
                onClick={() => void onRefreshContext()}
                aria-label="Refresh context stats"
              >
                <RefreshCw size={14} />
              </button>
            </div>

            {contextStats ? (
              <>
                <div className="context-stats-row">
                  <span>
                    未圧縮: <strong>{contextStats.uncompressed_messages}</strong> / 圧縮済:{" "}
                    <strong>{contextStats.compressed_messages}</strong>
                  </span>
                  <span>
                    {contextStats.estimated_chars.toLocaleString()} /{" "}
                    {contextStats.threshold_chars.toLocaleString()} chars
                  </span>
                </div>
                <div className="progress-track">
                  <div
                    className={`progress-fill ${ratio >= 85 ? "warn" : ""}`}
                    style={{ width: `${ratio}%` }}
                  />
                </div>
                {contextStats.has_summary && (
                  <details className="thinking-box">
                    <summary>現在の圧縮サマリー</summary>
                    <pre className="thinking-text">{contextStats.context_summary}</pre>
                  </details>
                )}
              </>
            ) : (
              <p className="settings-hint">読み込み中...</p>
            )}

            <button
              type="button"
              className="btn btn-sm btn-ghost full-width"
              disabled={busy || !sessionId}
              onClick={() => void onCompressContext()}
            >
              <Minimize2 size={14} />
              <span>今すぐ圧縮</span>
            </button>
          </section>

          {/* 3. Web Push & Voice */}
          <section className="settings-card">
            <div className="settings-card-header">
              <span className="settings-title">
                <Bell size={15} />
                <span>Web Push 通知 & 音声入力</span>
              </span>
              {pushConfig && (
                <span className="meta-pill">登録数: {pushConfig.subscription_count}</span>
              )}
            </div>

            <p className="settings-hint">
              承認待ち・完了・エラーをスマホへ通知します。実機での有効化には HTTPS（例:
              <code>tailscale serve</code>）および PWA 登録が必要です。
            </p>

            <div className="settings-btn-row">
              {pushSubscribed ? (
                <button
                  type="button"
                  className="btn btn-sm btn-reject"
                  disabled={busy}
                  onClick={() => void handleDisablePush()}
                >
                  <BellOff size={14} />
                  <span>通知を解除</span>
                </button>
              ) : (
                <button
                  type="button"
                  className="btn btn-sm btn-approve"
                  disabled={busy || !pushConfig?.enabled}
                  onClick={() => void handleEnablePush()}
                >
                  <Bell size={14} />
                  <span>通知を有効化</span>
                </button>
              )}

              <button
                type="button"
                className="btn btn-sm btn-ghost"
                disabled={busy || !pushConfig?.subscription_count}
                onClick={() => void onTestPush()}
              >
                <Send size={13} />
                <span>テスト送信</span>
              </button>
            </div>

            <label className="field-label">
              <span>音声入力の認識言語</span>
              <select
                className="session-select"
                value={voiceLang}
                onChange={(e) => onVoiceLangChange(e.target.value)}
              >
                <option value="ja-JP">日本語 (ja-JP)</option>
                <option value="en-US">English (en-US)</option>
              </select>
            </label>
          </section>
        </div>
      </div>
    </div>
  );
}
