import type { SSEConnectionStatus, SSEEventEnvelope } from "../types";

const KNOWN_EVENTS = [
  "state_changed",
  "session_updated",
  "message_created",
  "reasoning_delta",
  "token_delta",
  "tool_call_started",
  "tool_call_result",
  "approval_requested",
  "approval_resolved",
  "plan_updated",
  "command_started",
  "command_output",
  "command_finished",
  "checkpoint_created",
  "checkpoint_rolled_back",
  "error",
];

function storageKey(sessionId: string): string {
  return `localpilot:lastEventId:${sessionId}`;
}

export function getStoredLastEventId(sessionId: string): number {
  try {
    const raw = sessionStorage.getItem(storageKey(sessionId));
    if (!raw) return 0;
    const n = Number.parseInt(raw, 10);
    return Number.isFinite(n) && n >= 0 ? n : 0;
  } catch {
    return 0;
  }
}

export function setStoredLastEventId(sessionId: string, id: number): void {
  try {
    sessionStorage.setItem(storageKey(sessionId), String(id));
  } catch {
    // ignore storage errors
  }
}

export interface SessionEventStreamOptions {
  sessionId: string;
  initialLastEventId: number;
  onEvent: (event: SSEEventEnvelope) => void;
  onStatusChange: (status: SSEConnectionStatus) => void;
}

/**
 * Manages an EventSource stream with Last-Event-ID persistence, deduplication,
 * and automatic reconnection when Android Chrome returns from background/offline.
 */
export class SessionEventStream {
  private readonly sessionId: string;
  private readonly onEvent: (event: SSEEventEnvelope) => void;
  private readonly onStatusChange: (status: SSEConnectionStatus) => void;
  private lastEventId: number;
  private es: EventSource | null = null;
  private closed = false;

  constructor(options: SessionEventStreamOptions) {
    this.sessionId = options.sessionId;
    this.lastEventId = Math.max(
      options.initialLastEventId,
      getStoredLastEventId(options.sessionId)
    );
    this.onEvent = options.onEvent;
    this.onStatusChange = options.onStatusChange;

    document.addEventListener("visibilitychange", this.handleVisibilityOrOnline);
    window.addEventListener("online", this.handleVisibilityOrOnline);
  }

  public start(): void {
    if (this.closed) return;
    this.openConnection();
  }

  public stop(): void {
    this.closed = true;
    document.removeEventListener("visibilitychange", this.handleVisibilityOrOnline);
    window.removeEventListener("online", this.handleVisibilityOrOnline);
    if (this.es) {
      this.es.close();
      this.es = null;
    }
    this.onStatusChange("disconnected");
  }

  public forceReconnect(): void {
    if (this.closed) return;
    if (this.es) {
      this.es.close();
      this.es = null;
    }
    this.openConnection();
  }

  private handleVisibilityOrOnline = (): void => {
    if (this.closed || document.visibilityState === "hidden") return;
    if (!this.es || this.es.readyState !== EventSource.OPEN) {
      this.forceReconnect();
    }
  };

  private openConnection(): void {
    const url = `/api/sessions/${encodeURIComponent(
      this.sessionId
    )}/events?last_event_id=${this.lastEventId}`;
    this.onStatusChange("reconnecting");

    const es = new EventSource(url);
    this.es = es;

    es.onopen = () => {
      if (this.closed || this.es !== es) return;
      this.onStatusChange("connected");
    };

    es.onerror = () => {
      if (this.closed || this.es !== es) return;
      this.onStatusChange("reconnecting");
    };

    const handler = (rawEvent: MessageEvent<string>) => {
      if (this.closed || this.es !== es) return;
      try {
        const parsed = JSON.parse(rawEvent.data) as SSEEventEnvelope;
        if (parsed.id <= this.lastEventId) {
          return;
        }
        this.lastEventId = parsed.id;
        setStoredLastEventId(this.sessionId, parsed.id);
        this.onEvent(parsed);
      } catch {
        // ignore malformed frames
      }
    };

    for (const eventName of KNOWN_EVENTS) {
      es.addEventListener(eventName, handler as EventListener);
    }
  }
}
