# LocalPilot ロードマップ

---

## Phase 1：MVP（実装済み）

- 単一プロジェクトでの Plan / Execute モード分離と 7 状態ステートマシン（SQLite 永続化）
- 6 つの基本ツール（`list_files` / `grep_search` / `read_file` / `update_plan` / `edit_file` / `run_command`）
- 承認ゲート（Diff プレビュー / コマンド確認 + Approve / Reject）と Shadow Ref Git 自動チェックポイント・ロールバック
- バックグラウンド `asyncio.Task` 実行、統一 SSE（`{ id, type, payload }` / `Last-Event-ID` 欠損復元）、`EventBus` フック
- 既存 DB 向け自動マイグレーション（`backend/app/db.py`）
- Android 縦画面向け 4 タブ Thin Client UI（`[Chat]` `[Plan / Tasks]` `[Diff]` `[Terminal]`）

---

## Phase 2：スマホ最適化・PWA 化・プレビュー連携（実装済み）

- **PWA 化**:
  - `frontend/public/manifest.webmanifest`、各種アイコン（`192x192` / `512x512` / `maskable` / `apple-touch-icon` / SVG）、`frontend/public/sw.js` を追加。
  - Service Worker は `/api/*` および `text/event-stream`（SSE）を完全にバイパスしつつ、アプリシェル・静的アセットをキャッシュ。
  - `beforeinstallprompt` を捕捉し、対応環境ではヘッダーにインストールボタンを表示。`env(safe-area-inset-top)` / `env(safe-area-inset-bottom)` / `overscroll-behavior: none` に対応。
- **モバイル向け Diff ビューア強化**:
  - `highlight.js` による 15 言語シンタックスハイライト、旧/新デュアル行番号ガター、ハンク（`@@ ... @@`）単位の折りたたみ、ファイル「すべて展開 / 折りたたむ」、折り返し（`WrapText`）切替を `DiffTab` と `ApprovalCard` の双方へ統合。
  - チェックポイント履歴に **変更プレビュー**（`GET /api/sessions/{id}/checkpoints/{cp_id}/diff`）と個別ロールバック機能を追加。
- **複数プロジェクト & 並列セッション管理**:
  - `projects` テーブルと `/api/projects`（一覧・バリデーション付き登録・削除。`ALLOWED_PROJECT_ROOTS` で登録可能ディレクトリを制限可能）。
  - `PROJECT_BASE_DIR` 配下への新規プロジェクト作成（`POST /api/projects/init`：`git init -b main` + 初回コミット）、既存フォルダ候補スキャン（`GET /api/projects/discover`）、リモートリポジトリの `git clone`（`POST /api/projects/clone`）に対応。
  - プロジェクト単位の `asyncio.Lock`（`SessionManager.get_project_lock`）で並列編集・チェックポイント・ロールバック時の `.git` 競合を防止。
  - `/api/events` グローバル概要 SSE ストリームと `WorkspaceDrawer` により、バックグラウンド並列セッションの状態・承認待ち・稼働中プレビュー数をリアルタイム把握・切替・停止可能。
- **Tailscale 経由のライブプレビュー連携**:
  - `run_command` に `background: true` オプションを追加し、`PreviewProcessManager` で開発サーバーを常駐管理。
  - `preview_detector.py` が ANSI エスケープを除去して Vite / Uvicorn / Next.js / Flask / Express / `http.server` 等のリッスンポートを検知し、統一 SSE イベント `preview_url_detected` を発行。
  - `TAILSCALE_HOST` / `PREVIEW_SCHEME` が未設定でも `window.location.hostname` から自動組み立てし、`[Chat]` と `[Terminal]` に「プレビューを開く」「コピー」「停止」ボタンを表示。

---

## Phase 3：快適化・ローカル LLM の弱点補強（実装済み）

- **モデル動的切り替え**:
  - `GET /api/models` で Strata 等の OpenAI 互換 `/models` エンドポイントを取得（到達不可時は `.env` 設定へ自動フォールバック）。
  - `PATCH /api/sessions/{session_id}/models` と `SettingsModal` から、`model_name`（Execute 用）および `plan_model_name`（Plan 用）をセッション単位／モード単位で動的切り替え。
- **コンテキスト自動圧縮**:
  - `backend/app/agent/context_compressor.py` がメッセージ数・推定文字数の閾値超過時に、古い会話履歴・ツール結果を LLM 要約（失敗時は抽出型フォールバック）して `sessions.context_summary` に保存し、`messages.is_compressed = 1` にマーク。
  - `assistant(tool_calls)` と `role="tool"` の組を分断しない安全カットオフ（`find_safe_compression_cutoff`）を実装。
  - `GET /api/sessions/{session_id}/context` と `POST /api/sessions/{session_id}/compress` による統計確認・手動圧縮、`context_compressed` SSE 通知、UI バナー表示に対応。
- **音声入力**:
  - `frontend/src/hooks/useVoiceInput.ts` による Web Speech API（`ja-JP` / `en-US`、リアルタイム途中経過表示）を搭載。
  - `STT_BASE_URL` 設定時は `MediaRecorder` → `POST /api/audio/transcribe` の OpenAI 互換 Whisper プロキシへフォールバック可能。
- **Web Push 通知**:
  - `backend/app/push_service.py`（EC P-256 VAPID 鍵自動生成・永続化、HTTP `404`/`410` 購読自動削除）と `backend/app/routers/push.py`（`/api/push/{config,subscribe,unsubscribe,test}`）を実装。
  - `EventBus.register_hook()` に接続し、「計画承認待ち」「ツール承認待ち」「タスク完了」「エラー発生」を通知。
  - `frontend/public/sw.js` の `push` / `notificationclick` により、通知タップで対象セッション・タブへ遷移。

