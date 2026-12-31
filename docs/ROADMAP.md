# LocalPilot 機能構成・ロードマップ

---

## 実装済み機能

### コアエージェント & 安全性
- **Plan / Execute モード分離と 7 状態ステートマシン**（SQLite WAL モード永続化）
- **6 つの基本ツール**（`list_files` / `grep_search` / `read_file` / `update_plan` / `edit_file` / `run_command`）
- **承認ゲート**（Diff プレビュー / コマンド確認 + Approve / Reject）と **Shadow Ref Git 自動チェックポイント・ロールバック**
- **バックグラウンド `asyncio.Task` 実行**、統一 SSE（`{ id, type, payload }` / `Last-Event-ID` 欠損復元）、`EventBus` フック
- **既存 DB 向け自動マイグレーション**（`backend/app/db.py`）
- **Android 縦画面向け 4 タブ Thin Client UI**（`[Chat]` `[Plan / Tasks]` `[Diff]` `[Terminal]`）

### モバイル UI・PWA・ワークスペース・プレビュー
- **PWA 対応 & 接続元識別**: 接続元（LAN / Tailscale / localhost）に応じてアプリ名とアイコンを自動切替する動的 `/manifest.webmanifest`（既定: `LocalPilot LAN` エメラルド / `LocalPilot TS` ブルー、`.env` の `PWA_NAME*` で変更可）、Service Worker（`/api/*` と SSE を完全バイパス）、`interactive-widget=resizes-content` + `visualViewport` 追従によるキーボード重なり防止。
- **シンタックスハイライト付き Diff ビューア**: `highlight.js`（15 言語）、旧/新デュアル行番号ガター、ハンク（`@@ ... @@`）折りたたみ、折り返し切替、チェックポイントごとの **復元前変更プレビュー** とロールバック。
- **複数プロジェクト & 並列セッション管理**:
  - `PROJECT_BASE_DIR` をベースとしたワークスペース管理。初回起動時に 0 件でもそのまま起動でき、ドロワーから **新規作成**（`POST /api/projects/init`：`git init -b main` + 初回コミット）、**フォルダ選択**（`GET /api/projects/discover`）、**Git Clone**（`POST /api/projects/clone`）を実行可能。
  - **安全なディレクトリ削除**: `PROJECT_BASE_DIR` 直下の実ディレクトリを対象に、登録済みプロジェクトの「登録のみ解除」と「ディスク上のフォルダ完全削除」、および検出一覧からの未登録フォルダ削除に対応。誤削除防止のため確認モーダルでフォルダ名の完全一致入力を必須とし、シンボリックリンク・保護パス・稼働中セッション/プレビューを拒否。
  - `ALLOWED_PROJECT_ROOTS` で登録可能ディレクトリを制限可能。プロジェクト単位の `asyncio.Lock` で並列 Git 競合を防止。
  - `/api/events` グローバル概要 SSE と `WorkspaceDrawer` による並列セッション状況確認・切替・停止。
- **Tailscale / LAN ライブプレビュー連携**:
  - `run_command` の `background: true` と `PreviewProcessManager` で開発サーバーを常駐管理し、ANSI 除去後のログからリッスンポートを自動検知して `preview_url_detected` SSE を発行。アクセス中のホスト名（LAN IP / Tailscale ホスト名）を優先した URL を生成。

### モデル切替・コンテキスト圧縮・音声入力・Web Push
- **モデル動的切り替え**: `GET /api/models` で Strata 互換 `/models` 一覧を取得（未接続時は設定値へフォールバック）し、`PATCH /api/sessions/{session_id}/models` と `SettingsModal` から Execute 用（`model_name`）/ Plan 用（`plan_model_name`）を切り替え。
- **コンテキスト自動圧縮**: `backend/app/agent/context_compressor.py` がメッセージ数・推定文字数の閾値超過時に、ツール呼び出し組を分断せず古い履歴を要約（失敗時は抽出型フォールバック）。手動圧縮・統計確認 API と UI バナーに対応。
- **音声入力**: `frontend/src/hooks/useVoiceInput.ts` による Web Speech API（`ja-JP` / `en-US`）に加え、`STT_BASE_URL` 設定時は OpenAI 互換 Whisper プロキシ（`POST /api/audio/transcribe`）へフォールバック。
- **Web Push 通知**: `backend/app/push_service.py`（EC P-256 VAPID 鍵自動生成・再利用、HTTP `404`/`410` 購読自動削除）と `backend/app/routers/push.py` を `EventBus` フックに接続し、計画承認待ち・ツール承認待ち・タスク完了・エラー発生を通知。

### 運用・TLS・管理 CLI
- **内蔵ローカル CA & 単一プロセス HTTP + LAN HTTPS**: 外部ツール（`mkcert` / `Caddy` 等）なしでローカル CA・サーバー証明書を発行し、1 プロセス内で HTTP（`127.0.0.1:8000`）と LAN HTTPS（`0.0.0.0:8443`）を同時待ち受け可能。`GET /api/tls/ca.crt` 公開証明書配布・`--http-local-only` による平文 LAN ポート閉鎖に対応。
- **統合管理 CLI（`./localpilot`）**: `setup` / `start` / `run` / `stop` / `restart` / `update` / `build` / `tailscale` / `tls` / `status` / `logs` / `test` / `link` / `unlink` / `service` を一括提供。

---

## 今後の拡張アイデア

- 端末・ネットワークに応じた簡易アクセス保護（任意パスコード / トークン認証）
- セッションのエクスポート・検索機能
- 実行中タスクの進捗通知・通知種別ごとのオン／オフ設定
