import type { SSEConnectionStatus, SSEEventEnvelope } from "../types";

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
 * Manages a per-session EventSource stream using the unified `{ id, type, payload }` frame format
 * via `onmessage` with Last-Event-ID replay and Android resume handling.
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

    es.onmessage = (rawEvent: MessageEvent<string>) => {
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
  }
}

/**
 * Subscribes to `/api/events` for live cross-session state, approval, and preview updates.
 */
export class OverviewEventStream {
  private readonly onEvent: (event: SSEEventEnvelope) => void;
  private es: EventSource | null = null;
  private closed = false;

  constructor(onEvent: (event: SSEEventEnvelope) => void) {
    this.onEvent = onEvent;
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
  }

  private handleVisibilityOrOnline = (): void => {
    if (this.closed || document.visibilityState === "hidden") return;
    if (!this.es || this.es.readyState !== EventSource.OPEN) {
      if (this.es) {
        this.es.close();
        this.es = null;
      }
      this.openConnection();
    }
  };

  private openConnection(): void {
    const es = new EventSource("/api/events");
    this.es = es;
    es.onmessage = (rawEvent: MessageEvent<string>) => {
      if (this.closed || this.es !== es) return;
      try {
        const parsed = JSON.parse(rawEvent.data) as SSEEventEnvelope;
        this.onEvent(parsed);
      } catch {
        // ignore malformed frames
      }
    };
  }
}
