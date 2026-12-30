# LocalPilot ロードマップ

Phase 1（MVP）では大きな作り直しなしに Phase 2 / Phase 3 へ拡張できるよう、DB スキーマ・`SessionManager`・`EventBus` / 統一 SSE フォーマット・フロントエンドのセーフエリア対応をあらかじめ設計に組み込んでいます。

---

## Phase 1（実装済み・拡張ポイント）

将来の拡張に向けて、以下の仕組みを Phase 1 時点で整備しています。

### 1. SQLite スキーマ（`backend/app/db.py`）
- `sessions` テーブルに以下の将来向けカラムを標準装備（既存 DB 向け自動マイグレーション `_run_migrations` 付き）:
  - `project_id TEXT NOT NULL DEFAULT 'default'` — 複数プロジェクト登録・切り替え（Phase 2）
  - `project_path TEXT NOT NULL DEFAULT ''` — セッションごとの対象ディレクトリ解決（Phase 2）
  - `model_name TEXT NOT NULL DEFAULT ''` — Execute モード / 既定使用モデル（Phase 3）
  - `plan_model_name TEXT` — Plan モード専用モデル上書き（Phase 3）
  - `context_summary TEXT NOT NULL DEFAULT ''` — コンテキスト自動圧縮時の要約格納先（Phase 3）
- `messages` テーブルに `is_compressed INTEGER NOT NULL DEFAULT 0` を保持し、要約済み履歴を LLM 送信時に除外可能（`update_session_context_summary` ヘルパー実装済み）。
- `events` テーブルの種別カラムを `type` に統一（旧 `event_type` からの自動リネームマイグレーション付き）。

### 2. 並列セッション管理（`backend/app/agent/session_manager.py`）
- `SessionManager` が `self._sessions: dict[str, SessionRuntime]` で `session_id` ごとの `asyncio.Task`・`approval_waiters`・`active_mode` を独立管理。
- ツール実行・Git チェックポイント・`/diff`・`/rollback` は `session.project_path` から対象ルートを解決（Phase 1 では安全のため新規セッション作成時に `TARGET_PROJECT_DIR` に固定）。
- `LLMClientProtocol.complete(..., model=...)` を通じて、Plan モード（`plan_model_name` 優先）と Execute モード（`model_name`）でモデルを切り替え可能。
- `_build_openai_messages()` は `context_summary` の自動挿入および `is_compressed=True` メッセージのスキップに対応済み。
- 旧 `app.agent.runner.AgentManager` は `SessionManager` への互換エイリアスとして維持。

### 3. 統一 SSE フォーマットとイベントフック（`backend/app/event_bus.py`）
- SSE フレームから固定の `event:` 行を廃止し、すべてのイベントを以下の統一 JSON ペイロードで配信:
  ```json
  {
    "id": 42,
    "type": "state_changed",
    "payload": { "...": "..." },
    "session_id": "...",
    "created_at": "..."
  }
  ```
- フロントエンド（`frontend/src/api/sse.ts`）は固定イベントリストを持たず `EventSource.onmessage` で受信するため、`preview_url_detected` や `push_notification_trigger` 等の新イベントをトランスポート層の変更なしで追加可能。
- `EventBus.register_hook(hook)` により、イベント永続化・SSE 配信後に安全な非同期フック（Phase 3 の Web Push 通知送信など）を差し込み可能。フック内の例外はログ出力のみでエージェントループを停止させない。

### 4. フロントエンド基盤（`frontend/`）
- `index.html` に `mobile-web-app-capable` / `apple-mobile-web-app-capable` / `black-translucent` を追加。
- `.header-bar` に `env(safe-area-inset-top)`、フッター・コンポーザーに `env(safe-area-inset-bottom)` を適用済み。
- ヘッダーのセッションドロップダウンに実行中・承認待ちマーカー（`● `）を表示。

---

## Phase 2：スマホ最適化・PWA化・プレビュー連携（予定）

- **PWA 化**:
  - `manifest.json`、アプリアイコン、Service Worker の追加による Android Chrome「ホーム画面に追加」対応（オフラインフォールバック含む）。
- **モバイル向け Diff ビューア強化**:
  - シンタックスハイライト付き Unified Diff 表示、ファイル・ハンク単位の折りたたみ操作改善、チェックポイント単位の比較・ロールバック UI。
- **複数プロジェクト & 並列セッション管理 UI**:
  - 自宅 PC 上の複数プロジェクトディレクトリを登録・管理する API（`projects` テーブル追加等）と、セッション作成時の `project_id` / `project_path` 選択 UI。
  - 並列実行中セッションの状態一覧画面・バッジ表示・ワンタップ切り替え。
- **Tailscale 経由のライブプレビュー連携**:
  - `run_command` 等の標準出力から開発サーバー（Vite / FastAPI 等）の起動・リッスンポートを検知し、統一 SSE イベント `preview_url_detected` を発行。
  - Tailscale ホスト名と組み合わせたプレビュー URL を `[Terminal]` タブおよび `[Chat]` 上にボタン表示し、スマホ実機ブラウザから直接動作確認。

---

## Phase 3：快適化・ローカル LLM の弱点補強（予定）

- **モデル動的切り替え**:
  - Strata 側の利用可能モデル一覧を取得し、スマホ UI から `model_name`（Execute 用高速モデル）および `plan_model_name`（Plan 用推論モデル）をセッション単位／モード単位で動的切り替え。
- **コンテキスト自動圧縮**:
  - トークン数／メッセージ数の閾値超過時に、古いツール実行結果・会話履歴を自動要約して `sessions.context_summary` に保存し、`messages.is_compressed = 1` にマークしてコンテキスト溢れと速度低下を防止。
- **音声入力**:
  - Android スマホのマイク（Web Speech API またはローカル Whisper エンドポイント）からプロンプトを音声入力。
- **Web Push 通知**:
  - `EventBus.register_hook()` に Web Push ディスパッチャを接続し、バックグラウンド実行中の「計画承認待ち（`WAITING_PLAN_APPROVAL`）」「ツール承認待ち（`WAITING_TOOL_APPROVAL`）」「タスク完了（`COMPLETED`）／エラー（`ERROR`）」をスマホへ通知。
