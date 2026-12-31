import { Copy, ExternalLink, Square } from "lucide-react";
import type { PreviewUrlItem } from "../types";

export function resolvePreviewUrl(item: PreviewUrlItem): string {
  const scheme = item.scheme === "https" ? "https" : "http";
  const path = item.path?.startsWith("/") ? item.path : `/${item.path ?? ""}`;
  const rawHost = typeof window !== "undefined" ? window.location.hostname.trim() : "";
  const bareHost = rawHost.replace(/^\[|\]$/g, "").toLowerCase();
  const isLoopback =
    !bareHost || bareHost === "localhost" || bareHost === "127.0.0.1" || bareHost === "::1";

  if (!isLoopback) {
    const formattedHost = bareHost.includes(":") ? `[${bareHost}]` : rawHost;
    return `${scheme}://${formattedHost}:${item.port}${path}`;
  }
  if (item.url && item.url.trim()) {
    return item.url.trim();
  }
  return `${scheme}://localhost:${item.port}${path}`;
}

interface PreviewCardProps {
  item: PreviewUrlItem;
  busy?: boolean;
  onCopy?: (url: string) => void;
  onStop?: (commandLogId: string) => void;
}

export function PreviewCard({ item, busy, onCopy, onStop }: PreviewCardProps) {
  const url = resolvePreviewUrl(item);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(url);
      onCopy?.(url);
    } catch {
      onCopy?.(url);
    }
  };

  return (
    <div className={`preview-card ${item.active ? "preview-active" : ""}`}>
      <div className="preview-info">
        <span
          className={`preview-dot ${item.active ? "live" : "stopped"}`}
          aria-label={item.active ? "Running" : "Stopped"}
        />
        <span className="preview-port">:{item.port}</span>
        <span className="preview-url-text">{url}</span>
      </div>
      <div className="preview-actions">
        <a
          className="btn btn-sm btn-primary"
          href={url}
          target="_blank"
          rel="noopener noreferrer"
        >
          <ExternalLink size={14} />
          <span>プレビューを開く</span>
        </a>
        <button
          type="button"
          className="icon-btn btn-sm-icon"
          onClick={() => void handleCopy()}
          title="URLをコピー"
          aria-label="Copy preview URL"
        >
          <Copy size={14} />
        </button>
        {item.is_background && item.active && onStop && (
          <button
            type="button"
            className="btn btn-sm btn-reject"
            disabled={busy}
            onClick={() => onStop(item.command_log_id)}
          >
            <Square size={12} fill="currentColor" />
            <span>停止</span>
          </button>
        )}
      </div>
    </div>
  );
}
