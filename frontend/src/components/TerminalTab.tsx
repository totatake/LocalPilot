import { RefreshCw } from "lucide-react";
import type { CommandLogRecord } from "../types";

interface TerminalTabProps {
  commands: CommandLogRecord[];
  loading: boolean;
  onRefresh: () => Promise<void>;
}

export function TerminalTab({ commands, loading, onRefresh }: TerminalTabProps) {
  return (
    <div className="panel-layout">
      <div className="panel-header">
        <span className="panel-title">実行履歴 ({commands.length})</span>
        <button
          type="button"
          className="icon-btn"
          onClick={() => void onRefresh()}
          disabled={loading}
          aria-label="Refresh commands"
        >
          <RefreshCw size={16} className={loading ? "spin" : ""} />
        </button>
      </div>

      <div className="panel-scroll">
        {commands.length === 0 ? (
          <div className="empty-state">
            <p className="empty-title">コマンド実行履歴はありません</p>
            <p className="empty-desc">
              Executeモードで run_command が承認・実行されると、ここにログが表示されます。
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
                  <code className="cmd-text">{cmd.command}</code>
                </summary>
                <div className="cmd-meta-row">
                  <span>workdir: {cmd.workdir}</span>
                  <span>
                    {new Date(cmd.started_at).toLocaleTimeString("ja-JP")}
                  </span>
                </div>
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
