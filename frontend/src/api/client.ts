import type {
  ApprovalRecord,
  CheckpointRecord,
  CommandLogRecord,
  CompressContextResponse,
  ContextStatsResponse,
  DeleteDirectoryResponse,
  DiffResponse,
  DiscoverProjectsResponse,
  HealthResponse,
  ModelsListResponse,
  PreviewUrlItem,
  ProjectRecord,
  PushConfigResponse,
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

  listModels: () => requestJson<ModelsListResponse>("/api/models"),

  listProjects: () => requestJson<ProjectRecord[]>("/api/projects"),

  discoverProjects: () =>
    requestJson<DiscoverProjectsResponse>("/api/projects/discover"),

  createProject: (path: string, name?: string, description?: string) =>
    requestJson<ProjectRecord>("/api/projects", {
      method: "POST",
      body: JSON.stringify({
        path,
        name: name?.trim() || undefined,
        description: description?.trim() || "",
      }),
    }),

  initProject: (
    name: string,
    description = "",
    initGit = true,
    displayName?: string
  ) =>
    requestJson<ProjectRecord>("/api/projects/init", {
      method: "POST",
      body: JSON.stringify({
        name: name.trim(),
        display_name: displayName?.trim() || undefined,
        description: description.trim(),
        init_git: initGit,
      }),
    }),

  cloneProject: (
    url: string,
    name?: string,
    description = "",
    displayName?: string
  ) =>
    requestJson<ProjectRecord>("/api/projects/clone", {
      method: "POST",
      body: JSON.stringify({
        url: url.trim(),
        name: name?.trim() || undefined,
        display_name: displayName?.trim() || undefined,
        description: description.trim(),
      }),
    }),

  deleteProject: (
    projectId: string,
    opts?: { deleteFiles?: boolean; confirmName?: string }
  ) => {
    const params = new URLSearchParams();
    if (opts?.deleteFiles) {
      params.set("delete_files", "true");
      params.set("confirm_name", opts.confirmName ?? "");
    }
    const qs = params.toString() ? `?${params.toString()}` : "";
    return requestJson<void>(`/api/projects/${encodeURIComponent(projectId)}${qs}`, {
      method: "DELETE",
    });
  },

  deleteProjectDirectory: (name: string, confirmName: string) =>
    requestJson<DeleteDirectoryResponse>("/api/projects/directories/delete", {
      method: "POST",
      body: JSON.stringify({
        name,
        confirm_name: confirmName,
      }),
    }),

  listSessions: (projectId?: string) => {
    const query = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
    return requestJson<SessionSummary[]>(`/api/sessions${query}`);
  },

  createSession: (title?: string, projectId?: string) =>
    requestJson<SessionSummary>("/api/sessions", {
      method: "POST",
      body: JSON.stringify({
        ...(title ? { title } : {}),
        ...(projectId ? { project_id: projectId } : {}),
      }),
    }),

  getSession: (sessionId: string) =>
    requestJson<SessionDetail>(`/api/sessions/${encodeURIComponent(sessionId)}`),

  updateSessionModels: (
    sessionId: string,
    modelName: string,
    planModelName: string
  ) =>
    requestJson<SessionDetail>(
      `/api/sessions/${encodeURIComponent(sessionId)}/models`,
      {
        method: "PATCH",
        body: JSON.stringify({
          model_name: modelName,
          plan_model_name: planModelName,
        }),
      }
    ),

  updateSessionSettings: (sessionId: string, maxAgentSteps: number) =>
    requestJson<SessionDetail>(
      `/api/sessions/${encodeURIComponent(sessionId)}/settings`,
      {
        method: "PATCH",
        body: JSON.stringify({
          max_agent_steps: maxAgentSteps,
        }),
      }
    ),

  resumeSession: (
    sessionId: string,
    opts?: { mode?: "auto" | "execute" | "plan"; maxSteps?: number; prompt?: string }
  ) =>
    requestJson<{
      accepted: boolean;
      mode: "plan" | "execute";
      state: string;
      max_steps: number;
    }>(`/api/sessions/${encodeURIComponent(sessionId)}/resume`, {
      method: "POST",
      body: JSON.stringify({
        mode: opts?.mode ?? "auto",
        ...(opts?.maxSteps !== undefined ? { max_steps: opts.maxSteps } : {}),
        ...(opts?.prompt !== undefined ? { prompt: opts.prompt } : {}),
      }),
    }),

  getContextStats: (sessionId: string) =>
    requestJson<ContextStatsResponse>(
      `/api/sessions/${encodeURIComponent(sessionId)}/context`
    ),

  compressContext: (sessionId: string) =>
    requestJson<CompressContextResponse>(
      `/api/sessions/${encodeURIComponent(sessionId)}/compress`,
      { method: "POST" }
    ),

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

  getCheckpointDiff: (sessionId: string, checkpointId: string) =>
    requestJson<DiffResponse>(
      `/api/sessions/${encodeURIComponent(sessionId)}/checkpoints/${encodeURIComponent(checkpointId)}/diff`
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

  stopCommand: (sessionId: string, commandLogId: string) =>
    requestJson<{ stopped: boolean; command_log_id: string }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/commands/${encodeURIComponent(commandLogId)}/stop`,
      { method: "POST" }
    ),

  listPreviews: (sessionId: string) =>
    requestJson<PreviewUrlItem[]>(
      `/api/sessions/${encodeURIComponent(sessionId)}/previews`
    ),

  getPushConfig: () => requestJson<PushConfigResponse>("/api/push/config"),

  subscribePush: (subscription: PushSubscriptionJSON) =>
    requestJson<unknown>("/api/push/subscribe", {
      method: "POST",
      body: JSON.stringify({
        endpoint: subscription.endpoint,
        keys: subscription.keys,
        user_agent: navigator.userAgent,
      }),
    }),

  unsubscribePush: (endpoint: string) =>
    requestJson<{ deleted: boolean }>("/api/push/unsubscribe", {
      method: "POST",
      body: JSON.stringify({ endpoint }),
    }),

  sendTestPush: () =>
    requestJson<{ sent: number; failed: number; removed: number }>(
      "/api/push/test",
      { method: "POST" }
    ),

  transcribeAudio: async (blob: Blob, language: string): Promise<{ text: string }> => {
    const form = new FormData();
    form.append("file", blob, "voice.webm");
    form.append("language", language);
    const resp = await fetch("/api/audio/transcribe", {
      method: "POST",
      body: form,
    });
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const data = await resp.json();
        if (data && typeof data.detail === "string") detail = data.detail;
      } catch {
        // ignore
      }
      throw new Error(detail);
    }
    return (await resp.json()) as { text: string };
  },
};
