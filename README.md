# LocalPilot

自宅PC上のローカルLLM（Strata 等の OpenAI 互換 API 経由で Qwen 等を実行）をバックエンドとし、Android スマートフォンから操作できるセルフホスト型コーディングエージェントです。

## 主な特徴

### コアエージェント & 安全性
- **バックグラウンド実行 & 再接続**: エージェントループを HTTP リクエストから分離された `asyncio.Task` として実行し、SQLite（WAL モード）へ全イベントを連番で永続化。統一 SSE（`{ id, type, payload }` / `Last-Event-ID` 対応）により、スマホのスリープ・切断・リロード後も欠損イベントを自動復元できます。
- **Plan / Execute モード分離**: `IDLE` / `PLANNING` / `WAITING_PLAN_APPROVAL` / `EXECUTING` / `WAITING_TOOL_APPROVAL` / `COMPLETED` / `ERROR` の 7 状態を SQLite で管理。Plan モードでは読み取り専用ツールと `update_plan` のみを許可。
- **6 つの基本ツール（Tool Calling）**: `list_files` / `grep_search`（`rg` 優先＋Python フォールバック） / `read_file` / `update_plan` / `edit_file`（事前検証・自動チェックポイント付き） / `run_command`（末尾 N 行トリミング＋フルログ保存）。
- **Shadow Ref 自動チェックポイント**: `refs/local-pilot/checkpoints/<id>` にスナップショットを保存し、`HEAD` ブランチ履歴を汚さず `.gitignore` 対象ファイルを保持したまま安全にロールバック可能。
- **パストラバーサル防止**: すべてのファイル操作・コマンド作業ディレクトリを各セッションのプロジェクトディレクトリ配下に制限。

### モバイル UI・PWA・ワークスペース・プレビュー
- **PWA 対応 & キーボード最適化**: `manifest.webmanifest`（明示的 `id` 付き）・各種アイコン・Service Worker（`/api/*` と SSE は完全バイパス）を備え、Android Chrome の「ホーム画面に追加 / アプリをインストール」でスタンドアロン動作します。`interactive-widget=resizes-content` + `visualViewport` 追従により、複数行入力中も仮想キーボードと入力欄が重なりません。
- **シンタックスハイライト付き Diff ビューア**: `highlight.js`（15 言語）による色分け、デュアル行番号ガター、ハンク（`@@ ... @@`）折りたたみ、折り返し切替、チェックポイントごとの **復元前変更プレビュー** に対応。
- **複数プロジェクト & 並列セッション管理**: ヘッダー左のレイヤーボタン（`WorkspaceDrawer`）から、`PROJECT_BASE_DIR` 配下への **新規作成**（`git init -b main` + 初回コミット）、既存フォルダの **フォルダ選択**（ワンタップ登録・絶対パス直接指定）、リモートリポジトリの **Git Clone** を行えます。複数セッションの並列稼働状況は `/api/events` グローバル SSE でリアルタイム確認・切替・停止できます。
- **Tailscale / LAN ライブプレビュー連携**: `run_command` で `background: true` を指定して開発サーバー（Vite / FastAPI / Next.js 等）を起動すると、出力からポートを自動検知して `[Chat]` および `[Terminal]` に「プレビューを開く」「URL コピー」「停止」ボタンを表示します。

### モデル切替・コンテキスト圧縮・音声入力・Web Push
- **モデル動的切り替え**: Strata の `/models` 一覧を取得し、ヘッダー右の設定ボタン（`SettingsModal`）からセッション単位で Execute 用（`model_name`）と Plan 用（`plan_model_name`）モデルを切り替えできます。
- **コンテキスト自動圧縮**: メッセージ数・文字数閾値を超過すると、古い履歴とツール結果を自動要約（失敗時は抽出型フォールバック）して `sessions.context_summary` に保存。設定モーダルからの確認・手動圧縮（「今すぐ圧縮」）にも対応。
- **音声入力**: チャット入力欄のマイクボタンから Web Speech API（`ja-JP` / `en-US`）で音声入力できます。`STT_BASE_URL` 設定時はローカル Whisper 互換 API プロキシ（`/api/audio/transcribe`）へのフォールバックにも対応。
- **Web Push 通知**: VAPID 鍵を自動生成・永続化し、バックグラウンド実行中の「計画承認待ち」「ツール承認待ち」「タスク完了」「エラー発生」をスマホへ通知。通知タップで該当セッション・タブを開きます（`tailscale serve` 等の HTTPS 環境必須）。

> 機能構成の詳細は [docs/ROADMAP.md](docs/ROADMAP.md) を参照してください。

---

## ディレクトリ構成

```text
LocalPilot/
├── localpilot                   # 統合管理CLI（setup / start / stop / update / tailscale / link / service）
├── .env.example
├── .gitignore
├── README.md
├── docs/
│   └── ROADMAP.md               # 機能構成・今後の拡張アイデア
├── backend/
│   ├── requirements.txt
│   ├── pytest.ini
│   ├── app/
│   │   ├── main.py              # FastAPI エントリポイント・PWA/SPA静的配信
│   │   ├── config.py            # .env 読み込み
│   │   ├── db.py                # aiosqlite（WALモード）・自動マイグレーション・CRUD
│   │   ├── models.py            # Enum / Pydantic DTO
│   │   ├── security.py          # パストラバーサル防止・コマンド警告解析
│   │   ├── preview_detector.py  # ポート検知・Tailscale URL生成・BGプロセス管理
│   │   ├── push_service.py      # VAPID鍵管理・Web Push配信・EventBusフック
│   │   ├── event_bus.py         # 連番イベント永続化・統一SSE / 概要SSE・フック
│   │   ├── llm_client.py        # OpenAI互換ストリーミングクライアント（/models取得・model切替対応）
│   │   ├── git_checkpoint.py    # Shadow Ref チェックポイント・diff・プレビュー・ロールバック
│   │   ├── tools/               # 6つの基本ツール（backgroundコマンド対応）
│   │   ├── agent/               # プロンプト・ステートマシン・SessionManager・ContextCompressor
│   │   └── routers/             # projects / push / sessions / workspace API
│   └── tests/                   # pytest 自動テスト
└── frontend/
    ├── package.json
    ├── vite.config.ts
    ├── public/
    │   ├── manifest.webmanifest # PWAマニフェスト
    │   ├── sw.js                # Service Worker（API/SSEバイパス・Web Push通知）
    │   └── icons/               # PNG / SVG / maskable アイコン
    └── src/
        ├── api/                 # REST & 統一SSE / Overview SSEクライアント
        ├── hooks/
        │   └── useVoiceInput.ts # Web Speech API / Whisper プロキシ音声入力フック
        ├── utils/highlight.ts   # highlight.js 言語登録
        ├── components/          # HeaderBar / TabBar / Chat / Plan / Diff / DiffViewer / Terminal / PreviewCard / WorkspaceDrawer / SettingsModal / ApprovalCard
        └── styles/app.css       # モバイル縦画面ダークUI・セーフエリア・hljs配色
```

---

## 前提環境

- Python 3.12+
- Node.js 20+ / npm
- Git
- （推奨）`ripgrep` (`rg`) — なければ Python 正規表現フォールバックが動作
- OpenAI 互換 API を提供するローカル LLM サーバー（Strata 経由の Qwen 等）

> **Windows 自宅 PC での推奨構成**: Strata は Windows Native 側のままでも、**LocalPilot 本体と対象リポジトリは WSL2（Ubuntu / `~/...` の ext4 領域）で動かすこと**を推奨します。Windows 11 の場合は `%USERPROFILE%\.wslconfig` に `[wsl2]` / `networkingMode=mirrored` を設定すると、WSL2→Windows（Strata）およびスマホ→WSL2（LocalPilot・ライブプレビュー）の双方がそのまま疎通します。

---

## セットアップ手順

### かんたんセットアップ（推奨：`./localpilot` CLI）

対話形式で `.env` 作成（LLM ポート自動検知・モデル一覧選択・`PROJECT_BASE_DIR`・`PORT`・Tailscale Serve 自動設定）、Python/Node 依存導入、`frontend/dist` ビルドまで一括で完了します。

```bash
cd ~/LocalPilot
./localpilot setup
./localpilot link    # 任意: ~/.local/bin/localpilot を作成し、どのディレクトリからでも起動可能に
```

### 日常の操作コマンド

```bash
./localpilot start              # 差分があれば自動ビルド/依存更新してバックグラウンド起動（TAILSCALE_SERVE=true ならHTTPS設定も自動実行）
./localpilot status             # PID・ヘルスチェック・モデル接続・Tailscale Serve 状態を表示
./localpilot logs -f            # ログをリアルタイム表示
./localpilot stop               # バックグラウンドサーバーを停止（--tailscale-off で Serve も解除）
./localpilot update             # git pull --ff-only → 依存更新 → 差分時のみフロントエンド再ビルド → 稼働中なら再起動
./localpilot tailscale on       # Tailnet 限定 HTTPS を有効化（off / status も可。Funnel は使いません）
./localpilot service install    # 任意: WSL2 の systemd --user 自動起動サービスを登録
```

> `.env` に `TAILSCALE_SERVE=true`（必要なら `TAILSCALE_SERVE_PORT=443`）を設定しておくと、`./localpilot start` だけで毎回 Tailscale Serve も自動設定されます。

---

### 手動セットアップ（リファレンス）

#### 1. 環境変数ファイルの作成

```bash
cp .env.example .env
```

`.env` を編集し、ご自身の環境に合わせて設定します。

```env
# 接続先 LLM（例: Strata のポートに合わせて変更）
LLM_BASE_URL=http://127.0.0.1:65276/v1
LLM_API_KEY=local-dummy-key
LLM_MODEL=qwen2.5-coder-32b-instruct

# 開発対象プロジェクトをまとめるベースディレクトリ
PROJECT_BASE_DIR=/home/user/projects
# ALLOWED_PROJECT_ROOTS=/home/user/projects

# Tailscale Serve & ライブプレビュー（任意。Funnel は使用しません）
# TAILSCALE_SERVE=false
# TAILSCALE_SERVE_PORT=443
# TAILSCALE_HOST=my-pc.tailxxxx.ts.net
# PREVIEW_SCHEME=http
# BACKGROUND_STARTUP_WAIT_SEC=8

# モデル切替デフォルト（任意）
# LLM_PLAN_MODEL=
# LLM_AVAILABLE_MODELS=qwen2.5-coder-32b-instruct,qwen2.5-coder-7b-instruct

# コンテキスト圧縮（任意）
# CONTEXT_COMPRESS_ENABLED=true
# CONTEXT_COMPRESS_CHAR_THRESHOLD=24000
# CONTEXT_COMPRESS_MIN_MESSAGES=12
# CONTEXT_COMPRESS_KEEP_RECENT=6

# 音声入力 STT プロキシ（任意。未設定時はブラウザ Web Speech API を使用）
# STT_BASE_URL=
# STT_API_KEY=local-dummy-key
# STT_MODEL=whisper-1

# Web Push 通知（任意。VAPID 鍵を空欄にすると DATA_DIR へ自動生成）
# PUSH_ENABLED=true
# VAPID_PUBLIC_KEY=
# VAPID_PRIVATE_KEY=
# VAPID_SUBJECT=mailto:localpilot@localhost
```

> - `PROJECT_BASE_DIR` 配下に個別リポジトリを作成・検出・クローンできます（未設定時は `ALLOWED_PROJECT_ROOTS` 先頭、または `~/projects` を使用します）。
> - `ALLOWED_PROJECT_ROOTS` を指定すると、UI から追加登録・新規作成・clone できるプロジェクトディレクトリをその配下に制限できます。
> - `TAILSCALE_HOST` を空のままにすると、スマホからアクセスしているホスト名（LAN IP や Tailscale IP）を自動利用してプレビュー URL を生成します。
> - `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` を空のままにすると、`DATA_DIR`（既定 `./backend/data`）へ EC P-256 鍵ペアを自動生成して再利用します。

#### 2. バックエンドのセットアップ

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cd ..
```

（`uv` をお使いの場合）

```bash
uv venv backend/.venv
uv pip install --python backend/.venv/bin/python -r backend/requirements.txt
```

#### 3. フロントエンドのセットアップ

```bash
cd frontend
npm install
npm run build
cd ..
```

---

## 起動手順

### A. 単一ポート本番モード（Android スマホ接続におすすめ）

通常は `./localpilot start`（フォアグラウンド実行なら `./localpilot run`）だけで起動できます。手動で起動する場合は、`.env` の相対パス（`./backend/data/...`）が揃うようリポジトリルートから実行してください。

```bash
cd ~/LocalPilot
backend/.venv/bin/uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8000
```

> **ポートの使い分け（重要）**
> ```text
> スマホ / PCブラウザ  ──▶  LocalPilot（--port 8000）  ──▶  Strata 等の LLM サーバー（.env の LLM_BASE_URL のポート）
> ```
> `--port 8000` は **LocalPilot 自身の待ち受けポート** です。Strata 側で別のポート（例: `65276` や `8080`）を使用している場合でも、ここには LLM 側のポートではなく LocalPilot 用のポート（`8000` など衝突しない番号）を指定してください。同じ番号を指定すると起動時にポートが衝突します。

- PC ブラウザ: `http://127.0.0.1:8000`
- Android スマホ（同一 LAN 内・HTTP）: `http://<PCのローカルIP>:8000`
- 外出先から接続する場合 / Android で PWA インストール・Web Push・音声入力を使う場合: **Tailscale** の閉域ネットワーク（Tailnet）内で HTTPS 化する **`./localpilot tailscale on`**（内部で `tailscale serve --bg --https=443 http://127.0.0.1:8000` を実行）を使用してください（Tailscale 管理画面の DNS 設定で **MagicDNS** と **HTTPS Certificates** を有効にするだけで利用できます）。**Tailscale Funnel はインターネット全体へ公開されてしまうため絶対に有効にしないでください。**

### B. 開発モード（ホットリロード）

ターミナル 1（バックエンド）:

```bash
cd ~/LocalPilot
backend/.venv/bin/uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8000 --reload
```

ターミナル 2（フロントエンド / `/api` をバックエンドへプロキシ）:

```bash
cd ~/LocalPilot/frontend
npm run dev
```

アクセス先: `http://<PCのIP>:5173`

---

## 動作確認フロー

1. 起動後、`http://<IP>:8000/api/health` を開き、`ok: true`・`project_base_dir`・`rg_available` を確認します。
2. 画面を開きます。初回起動時（プロジェクト未登録時）は `WorkspaceDrawer` が自動で開くため、**「新規作成」**（`git init -b main` + 初回コミット）、**「フォルダ選択」**（`PROJECT_BASE_DIR` 配下の既存フォルダ登録）、または **「Git Clone」** でプロジェクトを追加します。
3. `[Chat]` タブから例として「README にセットアップ概要を追記して」などを送信します。
4. 状態バッジが `PLANNING` → `WAITING_PLAN_APPROVAL` に遷移したら、`[Plan / Tasks]` タブで `implementation_plan.md` を確認し、**「計画を承認して実装開始」** をタップします。
5. `edit_file` や `run_command` が呼ばれると `WAITING_TOOL_APPROVAL` で一時停止し、Diff プレビュー / コマンド承認カードが表示されます。
   - **Reject**（差し戻し理由テキスト任意）で LLM に修正を促すことができます。
   - **Approve** で適用前に Git 自動チェックポイントを作成してから実行されます。
6. `[Diff]` タブで現在の `git diff`（新規未追跡ファイル含む）と **最新チェックポイントへロールバック** ボタンの動作を確認します。
7. `[Terminal]` タブで `run_command` の実行履歴・フル出力を確認します。`background: true` で開発サーバーを起動した場合は、`[Chat]` と `[Terminal]` に表示されるライブプレビューボタンからアクセス・停止できます。
8. Android Chrome での PWA インストールは、`tailscale serve --bg 8000` で発行した **`https://`** URL を開いた上で、メニューから「ホーム画面に追加 / アプリをインストール」（またはヘッダーのインストールアイコン）を実行してください。
   - **補足**: ブラウザ仕様上、`http://<IP>:8000` や `http://<host>.ts.net:8000` のような平文 HTTP 環境では、Android Chrome に **「このアプリはインストールできません」** と表示され、Service Worker・Web Push・マイク音声入力も制限されます。
9. 実行中や承認待ちの状態でスマホのブラウザをリロードしても、状態・メッセージ・承認カードが復元されることを確認できます。
10. ヘッダー右の設定ボタン（`SettingsModal`）から、以下を確認できます。
    - **モデル動的切り替え**: Strata の `/models` から取得したモデル一覧を選び、Execute 用 / Plan 用モデルを切り替えます。
    - **コンテキスト圧縮**: 推定文字数・要約プレビューを確認し、必要に応じて **「今すぐ圧縮」** を実行できます。
    - **Web Push 通知**: **「通知を有効にする」** → **「テスト通知を送信」** で受信を確認します（HTTPS 必須）。
11. チャット入力欄のマイクボタンで音声入力（`ja-JP` / `en-US`）を試せます。`STT_BASE_URL` を設定した場合は Whisper 互換 API 経由での文字起こしにも自動フォールバックします。

---

## テスト実行

### バックエンドテスト（pytest）

```bash
cd backend
.venv/bin/pytest -v
```

### フロントエンド型チェック & ビルド

```bash
cd frontend
npm run build
```

---

## セキュリティ上の注意

- LocalPilot にはユーザー認証機能が含まれていません。**インターネットへ直接公開せず**、必ず自宅 LAN または Tailscale 等の閉域ネットワーク内でのみ利用してください（**Tailscale Funnel は無効のまま**にし、HTTPS 化が必要な場合は自分の Tailnet 内に限定される `tailscale serve` のみを使用してください）。
- `edit_file` / `run_command` の承認カードは実行前に内容を必ず確認し、警告バナーが表示されたコマンドは慎重に判断してください。
