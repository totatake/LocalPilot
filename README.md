# LocalPilot

自宅PC上のローカルLLM（Strata 等の OpenAI 互換 API 経由で Qwen 等を実行）をバックエンドとし、Android スマートフォンから操作できるセルフホスト型コーディングエージェント **Phase 1（MVP）** です。

## 主な特徴（Phase 1）

- **バックグラウンド実行 & 再接続**: エージェントループを HTTP リクエストから分離された `asyncio.Task` として実行し、SQLite（WAL モード）へ全イベントを連番で永続化。SSE（`Last-Event-ID` 対応）により、スマホのスリープ・切断・リロード後も欠損イベントを自動復元できます。
- **Plan / Execute モード分離**:
  - `IDLE` / `PLANNING` / `WAITING_PLAN_APPROVAL` / `EXECUTING` / `WAITING_TOOL_APPROVAL` / `COMPLETED` / `ERROR` の 7 状態を SQLite で管理。
  - Plan モードでは読み取り専用ツール（`list_files`, `grep_search`, `read_file`）と `update_plan` のみを許可し、`implementation_plan.md` を作成してユーザー承認を待ちます。
- **6 つの基本ツール（Tool Calling）**:
  1. `list_files`: `.gitignore` 等を除外したファイル一覧
  2. `grep_search`: キーワード / 正規表現検索（`rg` 優先、未導入時は Python フォールバック）
  3. `read_file`: `start_line` 〜 `end_line` 指定の行番号付き読み込み
  4. `update_plan`: セッションごとの `implementation_plan.md` 作成・更新
  5. `edit_file`: Execute モードのみ。Search & Replace 置換・新規作成対応。不一致・複数一致時はエラー終了せず修正を促すツール結果を返却。承認・適用直前にローカル Git の Shadow Ref で自動チェックポイントを作成。
  6. `run_command`: Execute モードのみ。プロジェクト配下で実行。承認必須。コンテキスト節約のため LLM へは末尾 N 行（既定 100 行）にトリミングして返し、フルログは `[Terminal]` タブ向けに保存。
- **Shadow Ref 自動チェックポイント**: `refs/local-pilot/checkpoints/<id>` にスナップショットを保存するため、対象リポジトリの `HEAD` ブランチ履歴を汚さず、`git diff` は常に作業全体の差分を表示できます。ロールバック時も `.gitignore` 対象ファイル（`.env`, `node_modules`, `.venv` 等）は削除されません。
- **モバイル縦画面向け 4 タブ UI**: 画面上部に `[Chat]` `[Plan / Tasks]` `[Diff]` `[Terminal]` を配置した軽量 Thin Client（React + Vite + TypeScript）。
- **パストラバーサル防止**: すべてのファイル操作・コマンド作業ディレクトリを `TARGET_PROJECT_DIR` 配下に制限（シンボリックリンク脱出・`.git/` 直接操作を拒否）。

> **Phase 1 スコープと将来ロードマップ**: PWA 化（Service Worker / `manifest.json`）、Web Push 通知、複数プロジェクト切り替え UI、Tailscale ライブプレビュー検知、音声入力、モデル動的切り替え UI、コンテキスト自動圧縮は Phase 2 以降の予定です。Phase 1 では作り直しなしで拡張できるよう、SQLite の将来向けカラム（`project_id`, `project_path`, `model_name`, `plan_model_name`, `context_summary`, `is_compressed`）、`SessionManager` による並列セッション構造、統一 SSE フォーマット `{ id, type, payload }`、および `EventBus` フックを備えています。詳細は [docs/ROADMAP.md](docs/ROADMAP.md) を参照してください。

---

## ディレクトリ構成

```text
local-pilot/
├── .env.example
├── .gitignore
├── README.md
├── docs/
│   └── ROADMAP.md               # Phase 2 / Phase 3 ロードマップと拡張ポイント
├── backend/
│   ├── requirements.txt
│   ├── pytest.ini
│   ├── app/
│   │   ├── main.py              # FastAPI エントリポイント・静的フロントエンド配信
│   │   ├── config.py            # .env 読み込み
│   │   ├── db.py                # aiosqlite（WALモード）・自動マイグレーション・スキーマ・CRUD
│   │   ├── models.py            # Enum / Pydantic DTO
│   │   ├── security.py          # パストラバーサル防止・コマンド警告解析
│   │   ├── event_bus.py         # 連番イベント永続化・統一SSE配信・フック・バッチ処理
│   │   ├── llm_client.py        # OpenAI互換ストリーミングクライアント（model切替対応）
│   │   ├── git_checkpoint.py    # Shadow Ref チェックポイント・diff・ロールバック
│   │   ├── tools/               # 6つの基本ツール
│   │   ├── agent/               # プロンプト・ステートマシン・SessionManager
│   │   └── routers/             # REST + SSE エンドポイント
│   └── tests/                   # pytest 自動テスト
└── frontend/
    ├── package.json
    ├── vite.config.ts
    └── src/
        ├── api/                 # REST & 統一SSE（onmessage / Last-Event-ID対応）クライアント
        ├── components/          # HeaderBar / TabBar / Chat / Plan / Diff / Terminal / ApprovalCard
        └── styles/app.css       # モバイル縦画面ダークUI（セーフエリア対応）
```

---

## 前提環境

- Python 3.12+
- Node.js 20+ / npm
- Git
- （推奨）`ripgrep` (`rg`) — なければ Python 正規表現フォールバックが動作
- OpenAI 互換 API を提供するローカル LLM サーバー（Strata 経由の Qwen 等）

---

## セットアップ手順

### 1. 環境変数ファイルの作成

```bash
cp .env.example .env
```

`.env` を編集し、ご自身の環境に合わせて設定します。

```env
LLM_BASE_URL=http://127.0.0.1:8080/v1
LLM_API_KEY=local-dummy-key
LLM_MODEL=qwen2.5-coder-32b-instruct
TARGET_PROJECT_DIR=/path/to/your/target-git-repo
```

> `TARGET_PROJECT_DIR` は Git 初期化済みのプロジェクトディレクトリを指定してください（自動チェックポイント・`git diff`・ロールバックが有効になります）。

### 2. バックエンドのセットアップ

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

### 3. フロントエンドのセットアップ

```bash
cd frontend
npm install
npm run build
cd ..
```

---

## 起動手順

### A. 単一ポート本番モード（Android スマホ接続におすすめ）

`frontend/dist` がビルド済みであれば、FastAPI 単独で API・SSE・UI のすべてを 1 ポート（既定 `8000`）で配信します。

```bash
cd backend
source .venv/bin/activate
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

- PC ブラウザ: `http://127.0.0.1:8000`
- Android スマホ（同一 LAN 内）: `http://<PCのローカルIP>:8000`
- 外出先から接続する場合: **Tailscale** 等のプライベート VPN 経由で `http://<PCのTailscale IP>:8000` にアクセスしてください（ルーターのポート開放は推奨しません）。

### B. 開発モード（ホットリロード）

ターミナル 1（バックエンド）:

```bash
cd backend
source .venv/bin/activate
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

ターミナル 2（フロントエンド / `/api` をバックエンドへプロキシ）:

```bash
cd frontend
npm run dev
```

アクセス先: `http://<PCのIP>:5173`

---

## 動作確認フロー

1. 起動後、`http://<IP>:8000/api/health` を開き、`ok: true`・`is_git_repo: true`・`project_name` を確認します。
2. 画面を開き、`[Chat]` タブから例として「README にセットアップ概要を追記して」などを送信します。
3. 状態バッジが `PLANNING` → `WAITING_PLAN_APPROVAL` に遷移したら、`[Plan / Tasks]` タブで `implementation_plan.md` を確認し、**「計画を承認して実装開始」** をタップします。
4. `edit_file` や `run_command` が呼ばれると `WAITING_TOOL_APPROVAL` で一時停止し、Diff プレビュー / コマンド承認カードが表示されます。
   - **Reject**（差し戻し理由テキスト任意）で LLM に修正を促すことができます。
   - **Approve** で適用前に Git 自動チェックポイントを作成してから実行されます。
5. `[Diff]` タブで現在の `git diff`（新規未追跡ファイル含む）と **最新チェックポイントへロールバック** ボタンの動作を確認します。
6. `[Terminal]` タブで `run_command` の実行履歴・フル出力を確認します。
7. 実行中や承認待ちの状態でスマホのブラウザをリロードしても、状態・メッセージ・承認カードが復元されることを確認できます。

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

- Phase 1 には認証機能が含まれていません。**インターネットへ直接公開せず**、必ず自宅 LAN または Tailscale 等の閉域ネットワーク内でのみ利用してください。
- `edit_file` / `run_command` の承認カードは実行前に内容を必ず確認し、警告バナーが表示されたコマンドは慎重に判断してください。
