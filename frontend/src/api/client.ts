import type {
  ApprovalRecord,
  CheckpointRecord,
  CommandLogRecord,
  DiffResponse,
  HealthResponse,
  RollbackResponse,
  SessionDetail,
  SessionSummary,
} from "../types";

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
  });
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const data = await resp.json();
      if (data && typeof data.detail === "string") {
        detail = data.detail;
      }
    } catch {
      // ignore non-JSON error bodies
    }
    throw new Error(detail);
  }
  if (resp.status === 204) {
    return undefined as T;
  }
  return (await resp.json()) as T;
}

export const api = {
  getHealth: () => requestJson<HealthResponse>("/api/health"),

  listSessions: () => requestJson<SessionSummary[]>("/api/sessions"),

  createSession: (title?: string) =>
    requestJson<SessionSummary>("/api/sessions", {
      method: "POST",
      body: JSON.stringify(title ? { title } : {}),
    }),

  getSession: (sessionId: string) =>
    requestJson<SessionDetail>(`/api/sessions/${encodeURIComponent(sessionId)}`),

  deleteSession: (sessionId: string) =>
    requestJson<void>(`/api/sessions/${encodeURIComponent(sessionId)}`, {
      method: "DELETE",
    }),

  sendMessage: (sessionId: string, content: string) =>
    requestJson<{ accepted: boolean }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/messages`,
      {
        method: "POST",
        body: JSON.stringify({ content }),
      }
    ),

  cancelSession: (sessionId: string) =>
    requestJson<{ cancelled: boolean; state: string }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/cancel`,
      { method: "POST" }
    ),

  approvePlan: (sessionId: string) =>
    requestJson<{ accepted: boolean; state: string }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/plan/approve`,
      { method: "POST" }
    ),

  decideApproval: (
    sessionId: string,
    approvalId: string,
    decision: "approve" | "reject",
    reason?: string
  ) =>
    requestJson<ApprovalRecord>(
      `/api/sessions/${encodeURIComponent(sessionId)}/approvals/${encodeURIComponent(approvalId)}/decision`,
      {
        method: "POST",
        body: JSON.stringify({
          decision,
          reason: reason?.trim() || undefined,
        }),
      }
    ),

  getDiff: (sessionId: string) =>
    requestJson<DiffResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/diff`),

  listCheckpoints: (sessionId: string) =>
    requestJson<CheckpointRecord[]>(
      `/api/sessions/${encodeURIComponent(sessionId)}/checkpoints`
    ),

  rollbackCheckpoint: (sessionId: string, checkpointId: string) =>
    requestJson<RollbackResponse>(
      `/api/sessions/${encodeURIComponent(sessionId)}/checkpoints/${encodeURIComponent(checkpointId)}/rollback`,
      { method: "POST" }
    ),

  listCommands: (sessionId: string) =>
    requestJson<CommandLogRecord[]>(
      `/api/sessions/${encodeURIComponent(sessionId)}/commands`
    ),
};
