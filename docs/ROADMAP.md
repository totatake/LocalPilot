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
  - プロジェクト単位の `asyncio.Lock`（`SessionManager.get_project_lock`）で並列編集・チェックポイント・ロールバック時の `.git` 競合を防止。
  - `/api/events` グローバル概要 SSE ストリームと `WorkspaceDrawer` により、バックグラウンド並列セッションの状態・承認待ち・稼働中プレビュー数をリアルタイム把握・切替・停止可能。
- **Tailscale 経由のライブプレビュー連携**:
  - `run_command` に `background: true` オプションを追加し、`PreviewProcessManager` で開発サーバーを常駐管理。
  - `preview_detector.py` が ANSI エスケープを除去して Vite / Uvicorn / Next.js / Flask / Express / `http.server` 等のリッスンポートを検知し、統一 SSE イベント `preview_url_detected` を発行。
  - `TAILSCALE_HOST` / `PREVIEW_SCHEME` が未設定でも `window.location.hostname` から自動組み立てし、`[Chat]` と `[Terminal]` に「プレビューを開く」「コピー」「停止」ボタンを表示。

---

## Phase 3：快適化・ローカル LLM の弱点補強（予定）

- **モデル動的切り替え**:
  - Strata 側の利用可能モデル一覧を取得し、スマホ UI から `model_name`（Execute 用高速モデル）および `plan_model_name`（Plan 用推論モデル）をセッション単位／モード単位で動的切り替え（DB カラムと `LLMClientProtocol.complete(..., model=...)` は整備済み）。
- **コンテキスト自動圧縮**:
  - トークン数／メッセージ数の閾値超過時に、古いツール実行結果・会話履歴を自動要約して `sessions.context_summary` に保存し、`messages.is_compressed = 1` にマークしてコンテキスト溢れと速度低下を防止（DB ヘルパーとプロンプト除外処理は整備済み）。
- **音声入力**:
  - Android スマホのマイク（Web Speech API またはローカル Whisper エンドポイント）からプロンプトを音声入力。
- **Web Push 通知**:
  - `EventBus.register_hook()` に Web Push ディスパッチャを接続し、バックグラウンド実行中の「計画承認待ち」「ツール承認待ち」「タスク完了／エラー」をスマホへ通知。
