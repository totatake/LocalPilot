# LocalPilot アーキテクチャ設計書

## 1. システム全体構成

LocalPilot は、PC 側バックエンド（FastAPI + SQLite + asyncio）にすべての推論・ツール実行・Git 管理・状態永続化を集約し、スマートフォン側（React + Vite + TypeScript PWA）を軽量な Thin Client として動作させる構成です。

```mermaid
flowchart LR
    PhoneLAN["Android PWA (LAN / Tailscale OFF)"]
    PhoneTS["Android PWA (Tailscale ON)"]
    Tailscale["tailscale serve (HTTPS 443)"]
    Server["LocalPilot server.py (単一プロセス)"]
    HTTP["HTTP 127.0.0.1:8000"]
    HTTPS["HTTPS 0.0.0.0:8443 (内蔵ローカル CA)"]
    App["FastAPI (main.py)"]
    Agent["SessionManager / asyncio.Task"]
    Bus["EventBus + EventBatcher"]
    DB[("SQLite WAL (local_pilot.db)")]
    Push["PushNotificationService (VAPID)"]
    Git["Git Shadow Ref / リポジトリ群"]
    LLM["Strata OpenAI 互換 API (Windows Host)"]

    PhoneLAN -->|"HTTPS 8443"| HTTPS
    PhoneTS -->|"Tailnet HTTPS"| Tailscale --> HTTP
    Server --> HTTP
    Server --> HTTPS
    HTTP --> App
    HTTPS --> App
    App --> Agent
    Agent -->|"ストリーミング推論"| LLM
    Agent -->|"ツール実行 / チェックポイント"| Git
    Agent --> Bus
    Bus --> DB
    Bus -->|"統一 SSE / 概要 SSE"| App
    Bus -->|"例外隔離フック"| Push
```

### 主要モジュール責務

#### バックエンド（`backend/app/`）
| ファイル / ディレクトリ | 責務 |
| --- | --- |
| `main.py` | FastAPI アプリ生成・Lifespan 初期化・接続元識別 `/manifest.webmanifest`・`/sw.js`・SPA 静的配信 |
| `server.py` | 単一プロセスでの HTTP + 任意 LAN HTTPS 同時起動ランナー（Uvicorn `Server` 並列制御） |
| `tls_manager.py` | 内蔵ローカル CA および SAN 付きサーバー証明書の生成・再利用・期限/秘密鍵保護管理 |
| `config.py` | Pydantic Settings による `.env` 読み込みとパス解決プロパティ |
| `db.py` | `aiosqlite`（WAL モード）永続化層・スキーマ定義・既存 DB 自動マイグレーション・CRUD |
| `models.py` | Enum（`SessionState` 等）・全 API 入出力 Pydantic DTO |
| `security.py` | パストラバーサル防止、`.git` 直接操作禁止、危険コマンド警告解析 |
| `event_bus.py` | 連番イベント永続化、統一 SSE フレーム整形、セッション/概要サブスクライブ、フック、デルタバッチ化（`EventBatcher`） |
| `llm_client.py` | OpenAI 互換ストリーミング推論、`<think>` タグ分離、`/models` 取得・フォールバック、空メッセージ例外の型名補完 |
| `git_checkpoint.py` | Shadow Ref（`refs/local-pilot/checkpoints/<id>`）作成、ワークスペース差分、復元前プレビュー差分、安全ロールバック |
| `preview_detector.py` | バックグラウンド開発サーバー常駐管理（`PreviewProcessManager`）、ANSI 除去・ポート検知・プレビュー URL 生成 |
| `push_service.py` | EC P-256 VAPID 鍵生成/再利用、`EventBus` フック接続、Web Push 配信と失効購読（`404`/`410`）自動削除 |
| `agent/state_machine.py` | 7 状態ステートマシン遷移テーブル・ガード |
| `agent/session_manager.py` | セッション単位の `asyncio.Task` 管理、プロジェクト単位 `asyncio.Lock`、Plan/Execute ループ・承認待機制御 |
| `agent/context_compressor.py` | 閾値判定、ツール組を壊さない安全なカットオフ算出、LLM 要約（失敗時抽出型フォールバック） |
| `agent/prompts.py` | Plan / Execute モード別システムプロンプト |
| `tools/` | `files.py`（`list_files` / `grep_search` / `read_file`）、`plan.py`（`update_plan`）、`edit.py`（`edit_file`）、`command.py`（`run_command`） |
| `routers/` | `projects.py` / `sessions.py` / `workspace.py` / `push.py` |

#### フロントエンド（`frontend/src/`）
| ファイル / ディレクトリ | 責務 |
| --- | --- |
| `App.tsx` | 全体状態管理、セッション/プロジェクト切替、SSE 接続・再接続同期、ディレクトリ削除連携 |
| `api/client.ts` | REST API クライアント（型付き `fetch` ラッパー） |
| `api/` (SSE) | セッション SSE（`Last-Event-ID` 追従）および `/api/events` グローバル概要 SSE |
| `components/HeaderBar.tsx` / `TabBar.tsx` | ヘッダー（ドロワー/設定/PWA インストール）、4 タブ切替 |
| `components/ChatTab.tsx` / `ApprovalCard.tsx` | チャット表示・ストリーミング描画・入力欄・Diff/コマンド承認カード |
| `components/PlanTab.tsx` | `implementation_plan.md` 表示と「計画を承認して実装開始」操作 |
| `components/DiffTab.tsx` / `DiffViewer.tsx` | `highlight.js`（15 言語）差分表示、ハンク折りたたみ、復元前プレビュー、ロールバック |
| `components/TerminalTab.tsx` / `PreviewCard.tsx` | コマンド履歴・フル出力、プレビュー URL カード（アクセス中ホスト名優先） |
| `components/WorkspaceDrawer.tsx` | プロジェクト切替/新規作成/フォルダ選択/Git Clone、セッション一覧・停止、フォルダ名完全一致確認付き削除モーダル |
| `components/SettingsModal.tsx` | モデル切替、コンテキスト圧縮状態・手動圧縮、Web Push 設定 |
| `hooks/useVoiceInput.ts` | Web Speech API および Whisper プロキシ fallback 音声入力 |
| `public/` | `manifest.webmanifest`（動的応答のベース）、`sw.js`（API/SSE バイパス・Web Push 受信）、ブルー/エメラルドアイコン群 |

---

## 2. セッション状態遷移（7 状態ステートマシン）

`backend/app/agent/state_machine.py` の `ALLOWED_TRANSITIONS` に基づきます。

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> PLANNING
    IDLE --> ERROR

    PLANNING --> WAITING_PLAN_APPROVAL
    PLANNING --> IDLE
    PLANNING --> ERROR

    WAITING_PLAN_APPROVAL --> PLANNING
    WAITING_PLAN_APPROVAL --> EXECUTING
    WAITING_PLAN_APPROVAL --> IDLE
    WAITING_PLAN_APPROVAL --> ERROR

    EXECUTING --> WAITING_TOOL_APPROVAL
    EXECUTING --> COMPLETED
    EXECUTING --> IDLE
    EXECUTING --> ERROR

    WAITING_TOOL_APPROVAL --> EXECUTING
    WAITING_TOOL_APPROVAL --> IDLE
    WAITING_TOOL_APPROVAL --> ERROR

    COMPLETED --> PLANNING
    COMPLETED --> ERROR

    ERROR --> PLANNING
    ERROR --> EXECUTING
    ERROR --> IDLE
```

| 現在状態 | 許可される遷移先 |
| --- | --- |
| `IDLE` | `PLANNING`, `ERROR` |
| `PLANNING` | `WAITING_PLAN_APPROVAL`, `IDLE`, `ERROR` |
| `WAITING_PLAN_APPROVAL` | `PLANNING`, `EXECUTING`, `IDLE`, `ERROR` |
| `EXECUTING` | `WAITING_TOOL_APPROVAL`, `COMPLETED`, `IDLE`, `ERROR` |
| `WAITING_TOOL_APPROVAL` | `EXECUTING`, `IDLE`, `ERROR` |
| `COMPLETED` | `PLANNING`, `ERROR` |
| `ERROR` | `PLANNING`, `EXECUTING`, `IDLE` |

---

## 3. 主要シーケンス（Plan → Execute → 承認 → チェックポイント）

```mermaid
sequenceDiagram
    actor User as ユーザー (Android PWA)
    participant API as FastAPI Router
    participant SM as SessionManager
    participant LLM as Strata LLM
    participant Git as git_checkpoint
    participant Bus as EventBus / SQLite

    User->>API: POST /api/sessions/{id}/messages
    API->>SM: submit_user_message() (asyncio.Task 起動)
    API-->>User: 202 Accepted
    SM->>Bus: state_changed (PLANNING)
    SM->>LLM: Plan モード推論 (読み取りツール + update_plan)
    LLM-->>SM: tool_calls (read_file / update_plan)
    SM->>Bus: plan_updated / state_changed (WAITING_PLAN_APPROVAL)
    Bus-->>User: SSE 配信 (+ Web Push 通知)

    User->>API: POST /api/sessions/{id}/plan/approve
    API->>SM: approve_plan()
    SM->>Bus: state_changed (EXECUTING)
    SM->>LLM: Execute モード推論 (edit_file / run_command 許可)
    LLM-->>SM: tool_call (edit_file)
    SM->>Bus: approval_requested / state_changed (WAITING_TOOL_APPROVAL)
    Bus-->>User: Diff 承認カード表示 (+ Web Push 通知)

    User->>API: POST /api/sessions/{id}/approvals/{aid}/decision (approve)
    API->>SM: decide_approval()
    SM->>Git: create_checkpoint() (Shadow Ref 作成)
    Git-->>SM: refs/local-pilot/checkpoints/...
    SM->>Bus: checkpoint_created
    SM->>Git: edit_file 適用
    SM->>Bus: approval_resolved / tool_call_result / state_changed (EXECUTING)
    SM->>LLM: 実行結果を返却して続行
    LLM-->>SM: 完了応答
    SM->>Bus: state_changed (COMPLETED)
    Bus-->>User: SSE 配信 (+ Web Push 通知)
```

---

## 4. データモデル（SQLite WAL / 8 テーブル）

`backend/app/db.py` のスキーマ定義に基づきます。起動時に `_run_migrations()` が既存 DB に対する不足カラム（`sessions.project_id`, `project_path`, `model_name`, `plan_model_name`, `max_agent_steps`, `context_summary`, `messages.is_compressed`, `command_logs.is_background`, `command_logs.preview_urls_json` 等）とインデックスを安全に追加します。

```mermaid
erDiagram
    projects {
        TEXT id PK
        TEXT name
        TEXT path UK
        TEXT description
        INTEGER is_default
        TEXT created_at
        TEXT updated_at
    }
    sessions {
        TEXT id PK
        TEXT title
        TEXT project_id
        TEXT project_path
        TEXT model_name
        TEXT plan_model_name
        INTEGER max_agent_steps
        TEXT context_summary
        TEXT state
        TEXT plan_markdown
        INTEGER plan_version
        TEXT error_message
        TEXT created_at
        TEXT updated_at
    }
    messages {
        INTEGER id PK
        TEXT session_id FK
        TEXT role
        TEXT content
        TEXT reasoning
        TEXT tool_calls_json
        TEXT tool_call_id
        TEXT tool_name
        INTEGER is_compressed
        TEXT created_at
    }
    events {
        INTEGER id PK
        TEXT session_id FK
        TEXT type
        TEXT payload_json
        TEXT created_at
    }
    checkpoints {
        TEXT id PK
        TEXT session_id FK
        TEXT approval_id
        TEXT git_ref
        TEXT commit_sha
        TEXT tree_sha
        TEXT reason
        TEXT created_at
    }
    tool_approvals {
        TEXT id PK
        TEXT session_id FK
        TEXT tool_call_id
        TEXT tool_name
        TEXT arguments_json
        TEXT preview_json
        TEXT status
        TEXT rejection_reason
        TEXT checkpoint_id FK
        TEXT created_at
        TEXT resolved_at
    }
    command_logs {
        TEXT id PK
        TEXT session_id FK
        TEXT approval_id FK
        TEXT command
        TEXT workdir
        TEXT status
        INTEGER exit_code
        TEXT output
        TEXT llm_output_tail
        INTEGER is_background
        TEXT preview_urls_json
        TEXT started_at
        TEXT finished_at
    }
    push_subscriptions {
        TEXT id PK
        TEXT endpoint UK
        TEXT p256dh
        TEXT auth
        TEXT user_agent
        TEXT created_at
        TEXT updated_at
    }

    projects ||--o{ sessions : "project_id"
    sessions ||--o{ messages : "CASCADE"
    sessions ||--o{ events : "CASCADE"
    sessions ||--o{ checkpoints : "CASCADE"
    sessions ||--o{ tool_approvals : "CASCADE"
    sessions ||--o{ command_logs : "CASCADE"
    checkpoints ||--o{ tool_approvals : "SET NULL"
    tool_approvals ||--o{ command_logs : "SET NULL"
```

---

## 5. REST API カタログ

### ワークスペース・ヘルス・TLS・モデル・STT（`routers/workspace.py`）
| Method | Path | 概要 |
| --- | --- | --- |
| `GET` | `/api/health` | ヘルス状態、`project_base_dir`、`rg_available`、`stt_available`、`push_enabled`、`https_enabled` / `https_port`、`default_max_agent_steps` |
| `GET` | `/api/tls/ca.crt` | 内蔵ローカル CA 公開証明書ダウンロード（秘密鍵混入ガード付き） |
| `GET` | `/api/models` | Strata `/models` 一覧（未接続時は設定値へフォールバック） |
| `POST` | `/api/audio/transcribe` | Whisper 互換 STT プロキシ（`STT_BASE_URL` 未設定時は `503`） |
| `GET` | `/api/events` | 全セッション概要 SSE（状態・承認・プレビュー・エラー） |
| `GET` | `/api/sessions/{session_id}/diff` | 現在の作業差分（未追跡ファイル含む）とチェックポイント一覧 |
| `GET` | `/api/sessions/{session_id}/checkpoints` | チェックポイント一覧 |
| `GET` | `/api/sessions/{session_id}/checkpoints/{checkpoint_id}/diff` | ロールバック復元前プレビュー差分 |
| `POST` | `/api/sessions/{session_id}/checkpoints/{checkpoint_id}/rollback` | セーフティスナップショット作成後に指定時点へ復元 |
| `GET` | `/api/sessions/{session_id}/commands` | コマンド実行履歴・出力・プレビュー情報 |
| `POST` | `/api/sessions/{session_id}/commands/{command_log_id}/stop` | 常駐バックグラウンドコマンド停止 |
| `GET` | `/api/sessions/{session_id}/previews` | セッション内プレビュー URL 一覧 |

### プロジェクト管理（`routers/projects.py`）
| Method | Path | 概要 |
| --- | --- | --- |
| `GET` | `/api/projects` | 登録済みプロジェクト一覧（`folder_name`, `can_delete_directory`, セッション数付与） |
| `GET` | `/api/projects/discover` | `PROJECT_BASE_DIR` 直下の候補検出（`can_delete_directory` 付き、隠しフォルダ除外） |
| `POST` | `/api/projects` | 既存ディレクトリを絶対パスで登録 |
| `POST` | `/api/projects/init` | `PROJECT_BASE_DIR` 配下に新規フォルダ作成（任意で `git init -b main`＋初回コミット）＋登録 |
| `POST` | `/api/projects/clone` | URL 検証後に `PROJECT_BASE_DIR` 配下へ `git clone`＋登録 |
| `POST` | `/api/projects/directories/delete` | `confirm_name` 完全一致確認後に `PROJECT_BASE_DIR` 直下フォルダを完全削除（登録済みなら DB も解除） |
| `DELETE` | `/api/projects/{project_id}` | 既定は DB 登録のみ解除。`?delete_files=true&confirm_name=<folder>` 指定時は完全削除 |

### セッション・承認・SSE（`routers/sessions.py`）
| Method | Path | 概要 |
| --- | --- | --- |
| `POST` | `/api/sessions` | 新規セッション作成（`project_id` 省略時は既定/先頭プロジェクト、任意 `max_agent_steps`） |
| `GET` | `/api/sessions` | セッション一覧（`?project_id=` 絞り込み、稼働状態付与） |
| `GET` | `/api/sessions/{session_id}` | セッション詳細（メッセージ・計画・保留承認・`last_active_mode`・`max_agent_steps` 等） |
| `PATCH` | `/api/sessions/{session_id}/models` | Execute 用 / Plan 用モデル動的切替 |
| `PATCH` | `/api/sessions/{session_id}/settings` | セッション単位の `max_agent_steps` 更新（`0` で既定値へリセット） |
| `POST` | `/api/sessions/{session_id}/resume` | `ERROR` 状態から直前モード（`EXECUTING` / `PLANNING`）で再開（`202`、未完了 `tool_calls` 補完付き） |
| `GET` | `/api/sessions/{session_id}/context` | コンテキスト統計・圧縮要約確認 |
| `POST` | `/api/sessions/{session_id}/compress` | コンテキスト手動圧縮（実行中は `409`） |
| `DELETE` | `/api/sessions/{session_id}` | セッション削除（実行中ならキャンセル後） |
| `POST` | `/api/sessions/{session_id}/messages` | ユーザー指示送信・エージェントループ起動（`202`） |
| `POST` | `/api/sessions/{session_id}/cancel` | 実行中タスクのキャンセル |
| `GET` | `/api/sessions/{session_id}/plan` | 現在の `implementation_plan.md` 取得 |
| `POST` | `/api/sessions/{session_id}/plan/approve` | 計画承認 → `EXECUTING` 遷移（`202`） |
| `GET` | `/api/sessions/{session_id}/approvals` | 承認履歴一覧（`?status=` 絞り込み） |
| `POST` | `/api/sessions/{session_id}/approvals/{approval_id}/decision` | `approve` / `reject`（任意 `reason`）決定 |
| `GET` | `/api/sessions/{session_id}/events` | セッション別統一 SSE（`Last-Event-ID` / `?last_event_id=` 対応） |

### Web Push（`routers/push.py`）
| Method | Path | 概要 |
| --- | --- | --- |
| `GET` | `/api/push/config` | Push 有効状態・VAPID 公開鍵・購読数 |
| `POST` | `/api/push/subscribe` | ブラウザ Push 購読の登録/更新 |
| `POST` | `/api/push/unsubscribe` | Push 購読解除 |
| `POST` | `/api/push/test` | テスト通知送信 |

---

## 6. 統一 SSE イベントカタログ

すべての SSE フレームは以下の形式で配信されます。

```json
{
  "id": 42,
  "type": "state_changed",
  "payload": { "...": "..." },
  "session_id": "...",
  "created_at": "2026-12-31T00:00:00+00:00"
}
```

| `type` | 概要 SSE 配信 | Web Push 発火 | 主な用途 |
| --- | --- | --- | --- |
| `state_changed` | 対象 | `WAITING_PLAN_APPROVAL` / `COMPLETED` / `ERROR` | セッション状態遷移通知 |
| `session_updated` | 対象 | - | タイトルや使用モデルの更新 |
| `message_created` | - | - | ユーザー / アシスタント / ツールメッセージ確定 |
| `token_delta` | - | - | 応答テキストのバッチ配信（`EventBatcher`） |
| `reasoning_delta` | - | - | `<think>` / 思考テキストのバッチ配信（`EventBatcher`） |
| `plan_updated` | - | - | `implementation_plan.md` 更新 |
| `tool_call_started` | - | - | ツール呼び出し開始 |
| `tool_call_result` | - | - | ツール実行結果確定 |
| `approval_requested` | 対象 | 対象 | `edit_file` / `run_command` 承認リクエスト |
| `approval_resolved` | 対象 | - | 承認 / 差し戻し確定 |
| `checkpoint_created` | - | - | Shadow Ref チェックポイント作成通知 |
| `checkpoint_rolled_back` | - | - | ロールバック完了通知 |
| `command_started` | - | - | コマンド実行開始 |
| `command_output` | - | - | コマンド標準出力/エラーのバッチ配信（`EventBatcher`） |
| `command_finished` | 対象 | - | コマンド終了・終了コード |
| `preview_url_detected` | 対象 | - | 開発サーバーのリッスンポート・プレビュー URL 検知 |
| `context_compressed` | - | - | 自動/手動コンテキスト圧縮完了 |
| `error` | 対象 | - | 実行エラー詳細 |

---

## 7. セキュリティ設計の要点

1. **閉じられたネットワーク前提**: ユーザー認証を持たない設計のため、Tailnet（`tailscale serve`、Funnel 不使用）と `Private` FW 限定の自宅 LAN でのみ運用する。
2. **LAN 平文ポートの最小化**: 内蔵ローカル CA（`8443`）構築後は `--http-local-only` と TCP `8000` FW 削除により、LAN 側を TLS 通信のみに絞れる。CA 秘密鍵は `chmod 600` で保持し、`/api/tls/ca.crt` は公開証明書であることと `PRIVATE KEY` 非混入を検証してから配信する。
3. **ファイルシステム隔離**:
   - 全ツールはセッションの `project_path` 配下へパス解決・検証し、`.git` 内部への直接アクセスやシンボリックリンク脱出を拒否。
   - ディレクトリ削除は `confirm_name` 完全一致、slug 検証、`is_symlink()` 先行判定、`PROJECT_BASE_DIR` 直下チェック、システム/ホーム/LocalPilot 本体/データ領域の保護、実行中セッション・稼働中プレビューのブロック（`409`）を多層適用。
4. **Git URL 検証**: クローン時は `https://` / `http://` / `ssh://` / SCP 形式のみ許可し、`file://` や `-` 始まりオプションインジェクションを拒否。
5. **コマンド実行の透明性**: すべての `run_command` は実行前に承認カードで全文・警告を表示し、サブプロセスは `exec` 形式とタイムアウト制御で扱う。

## コンテキスト窓スケーリング

`Settings.context_scale` / `effective_compress_char_threshold` / `effective_command_tail_lines` が `LLM_CONTEXT_WINDOW_TOKENS` から圧縮しきい値とツール出力上限を導出する。未設定(0)時は従来の保守的な既定値。明示設定は常に優先。
