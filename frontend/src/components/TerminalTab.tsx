import { RefreshCw, Square } from "lucide-react";
import type { CommandLogRecord, PreviewUrlItem } from "../types";
import { PreviewCard } from "./PreviewCard";

interface TerminalTabProps {
  commands: CommandLogRecord[];
  previews: PreviewUrlItem[];
  loading: boolean;
  busy: boolean;
  onRefresh: () => Promise<void>;
  onStopCommand: (commandLogId: string) => Promise<void>;
  onCopyUrl: (url: string) => void;
}

export function TerminalTab({
  commands,
  previews,
  loading,
  busy,
  onRefresh,
  onStopCommand,
  onCopyUrl,
}: TerminalTabProps) {
  const activePreviews = previews.filter((p) => p.active);

  return (
    <div className="panel-layout">
      <div className="panel-header">
        <span className="panel-title">実行履歴 ({commands.length})</span>
        <button
          type="button"
          className="icon-btn compact"
          onClick={() => void onRefresh()}
          disabled={loading}
          aria-label="Refresh commands"
        >
          <RefreshCw size={15} className={loading ? "spin" : ""} />
        </button>
      </div>

      {activePreviews.length > 0 && (
        <div className="terminal-previews-bar">
          <div className="terminal-previews-label">稼働中のライブプレビュー</div>
          {activePreviews.map((item) => (
            <PreviewCard
              key={`${item.command_log_id}-${item.port}`}
              item={item}
              busy={busy}
              onCopy={onCopyUrl}
              onStop={(id) => void onStopCommand(id)}
            />
          ))}
        </div>
      )}

      <div className="panel-scroll">
        {commands.length === 0 ? (
          <div className="empty-state">
            <p className="empty-title">コマンド実行履歴はありません</p>
            <p className="empty-desc">
              Executeモードで run_command が承認・実行されると、ここにログが表示されます。
              開発サーバーを background: true で起動すると、Tailscale / LAN プレビューボタンが出現します。
            </p>
          </div>
        ) : (
          <div className="terminal-list">
            {commands.map((cmd) => (
              <details key={cmd.id} className="cmd-card" open>
                <summary className="cmd-card-header">
                  <span className={`cmd-status cmd-${cmd.status.toLowerCase()}`}>
                    {cmd.status}
                    {cmd.exit_code !== null ? ` (${cmd.exit_code})` : ""}
                  </span>
                  {cmd.is_background && <span className="mini-tag">BG</span>}
                  <code className="cmd-text">{cmd.command}</code>
                </summary>
                <div className="cmd-meta-row">
                  <span>workdir: {cmd.workdir}</span>
                  <span className="cmd-meta-right">
                    {new Date(cmd.started_at).toLocaleTimeString("ja-JP")}
                    {cmd.is_background && cmd.status === "RUNNING" && (
                      <button
                        type="button"
                        className="btn btn-sm btn-reject inline-stop-btn"
                        disabled={busy}
                        onClick={() => void onStopCommand(cmd.id)}
                      >
                        <Square size={11} fill="currentColor" />
                        <span>停止</span>
                      </button>
                    )}
                  </span>
                </div>
                {cmd.preview_urls && cmd.preview_urls.length > 0 && (
                  <div className="cmd-preview-box">
                    {cmd.preview_urls.map((p) => (
                      <PreviewCard
                        key={`${cmd.id}-${p.port}`}
                        item={{ ...p, active: cmd.is_background && cmd.status === "RUNNING" }}
                        busy={busy}
                        onCopy={onCopyUrl}
                        onStop={(id) => void onStopCommand(id)}
                      />
                    ))}
                  </div>
                )}
                <pre className="terminal-output">
                  {cmd.output || "(出力なし)"}
                </pre>
              </details>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
