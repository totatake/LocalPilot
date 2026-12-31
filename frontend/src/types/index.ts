export type SessionState =
  | "IDLE"
  | "PLANNING"
  | "WAITING_PLAN_APPROVAL"
  | "EXECUTING"
  | "WAITING_TOOL_APPROVAL"
  | "COMPLETED"
  | "ERROR";

export type ApprovalStatus = "PENDING" | "APPROVED" | "REJECTED" | "CANCELLED";

export type CommandStatus =
  | "RUNNING"
  | "COMPLETED"
  | "FAILED"
  | "TIMED_OUT"
  | "CANCELLED";

export type TabId = "chat" | "plan" | "diff" | "terminal";

export type SSEConnectionStatus = "connected" | "reconnecting" | "disconnected";

export interface ProjectRecord {
  id: string;
  name: string;
  path: string;
  folder_name?: string;
  description: string;
  is_default: boolean;
  exists: boolean;
  is_git_repo: boolean;
  can_delete_directory?: boolean;
  active_session_count: number;
  total_session_count: number;
  created_at: string;
  updated_at: string;
}

export interface ProjectCandidate {
  name: string;
  path: string;
  is_git_repo: boolean;
  already_registered: boolean;
  can_delete_directory?: boolean;
}

export interface DiscoverProjectsResponse {
  base_dir: string;
  exists: boolean;
  allowed_roots: string[];
  candidates: ProjectCandidate[];
}

export interface DeleteDirectoryResponse {
  deleted: boolean;
  name: string;
  path: string;
  unregistered_project_id: string | null;
}

export interface PreviewUrlItem {
  command_log_id: string;
  port: number;
  url: string;
  local_url: string;
  scheme: string;
  path: string;
  is_background: boolean;
  active: boolean;
}

export interface SessionSummary {
  id: string;
  title: string;
  project_id: string;
  project_path: string;
  model_name: string;
  plan_model_name: string | null;
  max_agent_steps?: number | null;
  state: SessionState;
  plan_version: number;
  error_message: string | null;
  is_running: boolean;
  has_pending_approval: boolean;
  active_preview_count: number;
  created_at: string;
  updated_at: string;
}

export interface ToolCallItem {
  id: string;
  type: "function";
  function: {
    name: string;
    arguments: string;
  };
}

export interface MessageRecord {
  id: number;
  session_id: string;
  role: "system" | "user" | "assistant" | "tool";
  content: string;
  reasoning: string;
  tool_calls: ToolCallItem[] | null;
  tool_call_id: string | null;
  tool_name: string | null;
  is_compressed?: boolean;
  created_at: string;
}

export interface ApprovalPreview {
  path?: string;
  is_new_file?: boolean;
  diff?: string;
  additions?: number;
  deletions?: number;
  command?: string;
  workdir?: string;
  timeout_sec?: number;
  warnings?: string[];
  background?: boolean;
}

export interface ApprovalRecord {
  id: string;
  session_id: string;
  tool_call_id: string;
  tool_name: string;
  arguments: Record<string, unknown>;
  preview: ApprovalPreview;
  status: ApprovalStatus;
  rejection_reason: string | null;
  checkpoint_id: string | null;
  created_at: string;
  resolved_at: string | null;
}

export interface CheckpointRecord {
  id: string;
  session_id: string;
  approval_id: string | null;
  git_ref: string;
  commit_sha: string;
  tree_sha: string;
  reason: string;
  created_at: string;
}

export interface CommandLogRecord {
  id: string;
  session_id: string;
  approval_id: string | null;
  command: string;
  workdir: string;
  status: CommandStatus;
  exit_code: number | null;
  output: string;
  llm_output_tail: string;
  is_background: boolean;
  preview_urls: PreviewUrlItem[];
  started_at: string;
  finished_at: string | null;
}

export interface SessionDetail {
  id: string;
  title: string;
  project_id: string;
  project_path: string;
  model_name: string;
  plan_model_name: string | null;
  max_agent_steps?: number | null;
  last_active_mode?: "plan" | "execute" | null;
  context_summary: string;
  state: SessionState;
  plan_markdown: string;
  plan_version: number;
  error_message: string | null;
  created_at: string;
  updated_at: string;
  messages: MessageRecord[];
  pending_approval: ApprovalRecord | null;
  latest_event_id: number;
}

export interface FileDiffItem {
  path: string;
  status: string;
  additions: number;
  deletions: number;
  diff: string;
}

export interface DiffResponse {
  is_git_repo: boolean;
  has_head: boolean;
  total_files: number;
  total_additions: number;
  total_deletions: number;
  files: FileDiffItem[];
  raw_diff: string;
  checkpoints: CheckpointRecord[];
  error: string | null;
}

export interface RollbackResponse {
  restored_files: number;
  removed_files: number;
  safety_checkpoint: CheckpointRecord | null;
  rolled_back_to: CheckpointRecord;
  diff: DiffResponse;
}

export interface HealthResponse {
  ok: boolean;
  project_name: string;
  target_project_dir: string;
  target_exists: boolean;
  is_git_repo: boolean;
  rg_available: boolean;
  llm_model: string;
  llm_base_url: string;
  tailscale_host: string;
  preview_scheme: string;
  project_base_dir?: string;
  project_count?: number;
  stt_available: boolean;
  push_enabled: boolean;
  https_enabled?: boolean;
  https_port?: number | null;
  default_max_agent_steps?: number;
}

export interface ModelInfo {
  id: string;
  owned_by: string;
  source: string;
}

export interface ModelsListResponse {
  models: ModelInfo[];
  default_model: string;
  default_plan_model: string | null;
  strata_reachable: boolean;
  error: string | null;
}

export interface ContextStatsResponse {
  session_id: string;
  total_messages: number;
  uncompressed_messages: number;
  compressed_messages: number;
  estimated_chars: number;
  threshold_chars: number;
  has_summary: boolean;
  context_summary: string;
  compress_enabled: boolean;
}

export interface CompressContextResponse {
  compressed: boolean;
  compressed_count: number;
  kept_count: number;
  before_chars: number;
  after_chars: number;
  summary: string;
}

export interface PushConfigResponse {
  enabled: boolean;
  vapid_public_key: string;
  subscription_count: number;
}

export interface SSEEventEnvelope {
  id: number;
  type: string;
  payload: Record<string, unknown>;
  session_id?: string;
  created_at?: string;
}
