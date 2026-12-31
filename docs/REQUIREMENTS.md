# LocalPilot 要件定義書

## 1. 目的と背景

LocalPilot は、自宅 PC 上で稼働するローカル LLM（Strata 等の OpenAI 互換 API 経由で Qwen 等を実行）をバックエンドとし、Android スマートフォンから安全かつ快適に操作できるセルフホスト型コーディングエージェントです。

- **クラウド不要のローカル完結**: ソースコードやプロンプトを外部 SaaS へ送らず、自宅 PC 上の LLM とローカル Git 環境のみで開発サイクルを完結します。
- **モバイル縦画面でのリモコン操作**: 重い推論・ツール実行・Git 管理・状態永続化は PC 側バックエンドに集約し、スマートフォン側は軽量な Thin Client（PWA）として振る舞います。
- **安全な承認ベース自動化**: ファイル編集やシェルコマンド実行の前に必ず人間が差分・コマンド内容を確認し、誤操作時もチェックポイントから即座に復元できる設計とします。

## 2. 想定利用環境・前提

| 項目 | 想定構成 |
| --- | --- |
| ホスト PC | Windows 11 + WSL2（Ubuntu、`networkingMode=mirrored`）または Linux |
| ローカル LLM | Strata 等の OpenAI 互換 API サーバー（例: `http://127.0.0.1:65276/v1`） |
| クライアント | Android スマートフォン（Chrome / スタンドアロン PWA）および PC ブラウザ |
| ネットワーク | 自宅 LAN（固定 IP + 内蔵ローカル CA HTTPS `8443`）および Tailscale 閉域網（`tailscale serve`、Funnel 不使用） |
| 作業ディレクトリ | WSL2 ext4 領域の `PROJECT_BASE_DIR`（例: `~/projects`）配下のリポジトリ |

## 3. 機能要件（FR）

### FR-01: エージェント実行基盤と状態管理
- バックエンドはエージェントループを HTTP リクエストから切り離された `asyncio.Task` として実行し、クライアント切断・スマホスリープ後も処理を継続する。
- セッションごとに 7 状態（`IDLE` / `PLANNING` / `WAITING_PLAN_APPROVAL` / `EXECUTING` / `WAITING_TOOL_APPROVAL` / `COMPLETED` / `ERROR`）を管理し、SQLite（WAL モード）へ永続化する。
- 不正な状態遷移はステートマシンで拒否する。
- サーバー再起動時は、実行途中で中断されたセッションを安全に整合・復元できるようにする。
- `ERROR` 状態（`MAX_AGENT_STEPS` 到達等）から、計画承認をやり直さず直前のモード（`EXECUTING` / `PLANNING`）でワンタップ再開できる（`POST /api/sessions/{session_id}/resume`）。未完了のツール呼び出しが残る場合は再開時に補完結果を自動挿入する。
- `MAX_AGENT_STEPS`（既定 `80`）はセッション単位で設定・既定値リセットが可能とする（`PATCH /api/sessions/{session_id}/settings`）。

### FR-02: Plan / Execute モード分離と基本ツール
- **Plan モード**は読み取り専用ツール（`list_files` / `grep_search` / `read_file`）と `update_plan` のみ利用可能とし、計画書（Markdown）を作成して `WAITING_PLAN_APPROVAL` で停止する。
- **Execute モード**はユーザーによる計画承認後に移行し、`edit_file` および `run_command` の利用を許可する。
- 6 つの基本ツールを提供する。
  1. `list_files`: `.gitignore` 等を除外したファイル一覧取得
  2. `grep_search`: `rg`（ripgrep）優先＋Python 正規表現フォールバック検索
  3. `read_file`: 行範囲（`start_line` 〜 `end_line`）指定読み込み（バイナリ拒否）
  4. `update_plan`: セッションに紐づく計画書（Markdown）の作成・更新
  5. `edit_file`: `old_str` / `new_str` 置換・新規作成（不一致・複数一致時はエラー終了せず修正案内を返却）
  6. `run_command`: プロジェクト配下でのコマンド実行（末尾 N 行トリミング＋フルログ保存、`background: true` による開発サーバー常駐対応）

### FR-03: 承認ゲートと差し戻し
- `edit_file`（Diff プレビュー付き）および `run_command`（コマンド内容＋危険度警告付き）の実行前に、必ず `WAITING_TOOL_APPROVAL` で一時停止する。
- ユーザーは `Approve` または `Reject`（任意の差し戻し理由テキスト付き）を実行できる。
- `Reject` 時は実行をスキップし、差し戻し理由をツール結果として LLM へ返却して再試行させる。

### FR-04: 自動チェックポイントとロールバック
- `edit_file` 適用直前（およびロールバック実行直前のセーフティ保存時）に、ローカル Git の Shadow Ref（`refs/local-pilot/checkpoints/<id>`）で自動チェックポイントを作成する。
- `HEAD` や作業ブランチ履歴を汚さず、`.gitignore` 対象ファイルを保持したまま復元できること。
- `[Diff]` タブで現在の差分およびチェックポイント復元前プレビューを確認し、ワンタップでロールバックできること。
- 同一プロジェクトに対する並列 Git 操作はプロジェクト単位の `asyncio.Lock` で直列化する。

### FR-05: 連番イベント永続化と SSE 再接続復元
- 思考テキスト、応答テキスト、ツール呼び出し、承認リクエスト、コマンド実行結果、プレビュー URL 検知、状態変化などのイベントに連番 ID を付与して SQLite に保存する。
- 統一フォーマット `{ "id": ..., "type": "...", "payload": { ... }, "session_id": "...", "created_at": "..." }` で SSE 配信し、`Last-Event-ID`（およびクエリ `last_event_id`）による欠損イベント再送に対応する。
- グローバル概要 SSE（`/api/events`）で複数セッションの状態変化・承認待ち・プレビュー検知を一覧へリアルタイム反映する。

### FR-06: モバイル向け 4 タブ UI と設定・ドロワー
- 縦画面操作を意識し、上部に `[Chat]` `[Plan / Tasks]` `[Diff]` `[Terminal]` の 4 タブを配置する。
- `[Diff]` タブは `highlight.js` によるシンタックスハイライト、デュアル行番号ガター、ハンク折りたたみ、折り返し切替に対応する。
- 仮想キーボード表示時に下部入力欄が隠れないよう、`interactive-widget=resizes-content` および `visualViewport` 追従でレイアウト調整する。
- `WorkspaceDrawer` からプロジェクト・並列セッションの切替・停止・新規作成・削除を行う。
- `SettingsModal` からモデル切替、最大ステップ数設定、コンテキスト圧縮確認・手動圧縮、Web Push 通知設定を行える。

### FR-07: 複数プロジェクト管理と安全なディレクトリ削除
- `PROJECT_BASE_DIR` 配下をワークスペースルートとし、未登録（0 件）でも正常起動する。
- UI から以下のプロジェクト操作を提供する。
  - **新規作成**: `mkdir` + 任意で `git init -b main`・初期 `README.md` / `.gitignore`・初回コミット（`POST /api/projects/init`）
  - **フォルダ検出・ワンタップ登録**: `PROJECT_BASE_DIR` 直下の候補を一覧表示（`GET /api/projects/discover`）し、登録または絶対パス直接指定で登録（`POST /api/projects`）
  - **Git Clone**: `https://` / `http://` / `ssh://` / SCP 形式 URL の検証後クローン（`POST /api/projects/clone`）
  - **プロジェクト登録解除**: 既定の `DELETE /api/projects/{project_id}`（`delete_files=false`）では DB 登録のみ解除し、ディスク上のファイルは保持する。
  - **安全なディレクトリ完全削除**: `PROJECT_BASE_DIR` 直下の実ディレクトリに限り、登録済みプロジェクト（`DELETE /api/projects/{project_id}?delete_files=true&confirm_name=...`）および検出一覧の未登録／登録済みフォルダ（`POST /api/projects/directories/delete`）からディスク削除できる。
    - 削除前に確認モーダルで**対象フォルダ名の完全一致入力**を必須とし、誤削除を防止する。
    - シンボリックリンク（`resolve()` 前判定）、保護パス（システムディレクトリ・ホーム・LocalPilot リポジトリ本体・データディレクトリ・`TARGET_PROJECT_DIR`）、`ALLOWED_PROJECT_ROOTS` 外、実行中セッション・稼働中バックグラウンドプレビューが存在するパスは拒否する。
    - `.git/objects/*` 等の読み取り専用ファイルを含むディレクトリも安全に削除できる。

### FR-08: ライブプレビュー連携
- `run_command` で `background: true` を指定した開発サーバープロセスを常駐管理し、ANSI エスケープ除去後の標準出力・標準エラーからリッスンポートを自動検知する。
- 検知結果を `preview_url_detected` イベントで配信し、`[Chat]` および `[Terminal]` に「プレビューを開く」「URL コピー」「停止」ボタンを表示する。
- プレビュー URL は、アクセス中のホスト名（LAN IP / Tailscale ホスト名）を優先して組み立てる（`TAILSCALE_HOST` 未設定時）。

### FR-09: モデル動的切り替え・コンテキスト圧縮
- `GET /api/models` で Strata 互換 API の `/models` 一覧を取得し（未接続時は `.env` 設定値へフォールバック）、セッション単位で Execute 用（`model_name`）と Plan 用（`plan_model_name`）モデルを切り替えられる。
- メッセージ数または推定文字数が閾値を超えた際、ツール呼び出し組（assistant tool_calls と tool 応答）を分断せず古い履歴を要約圧縮して `sessions.context_summary` に保存する（LLM 要約失敗時は抽出型フォールバック）。手動圧縮・統計確認 API も提供する。

### FR-10: 音声入力と Web Push 通知
- ブラウザ標準 Web Speech API（`ja-JP` / `en-US`）による音声入力に対応し、`STT_BASE_URL` 設定時は OpenAI 互換 Whisper プロキシ（`POST /api/audio/transcribe`）へのフォールバックに対応する。
- EC P-256 VAPID 鍵を自動生成・永続化し、EventBus フック経由で「計画承認待ち」「ツール承認待ち」「タスク完了」「エラー発生」を Web Push 通知する。HTTP `404` / `410` 応答の失効購読は自動削除する。

### FR-11: 内蔵ローカル CA による LAN HTTPS とハイブリッド運用
- 外部ツール（`mkcert` / `Caddy` 等）なしで、内蔵ローカル CA と LAN IP SAN 付きサーバー証明書を生成・管理する（`./localpilot tls init <LAN_IP>`）。
- 単一プロセス内で HTTP（例: `127.0.0.1:8000`、`tailscale serve` 転送用）と HTTPS（例: `0.0.0.0:8443`、宅内 LAN 用）を同時待ち受けできる。
- `GET /api/tls/ca.crt` で公開 CA 証明書のみ配布し、秘密鍵の誤配信を厳格に防止する。
- LAN HTTPS 確立後は `--http-local-only` と TCP `8000` FW ルール削除により、LAN 上の平文 HTTP 待ち受けを閉じられる。

### FR-12: 接続元識別 PWA と統合管理 CLI
- `/manifest.webmanifest` は接続元ヘッダー・ホストに応じてアプリ名とアイコンを自動切替する（既定: LAN 接続は `LocalPilot LAN`＋エメラルド、Tailscale 接続は `LocalPilot TS`＋ブルー、ローカルは `LocalPilot`）。`.env` の `PWA_NAME*` でカスタマイズ可能。
- Service Worker（`/sw.js`）は `/api/*` と SSE を完全バイパスし、静的アプリシェルのみキャッシュする。
- 統合管理 CLI（`./localpilot`）でセットアップ（`setup`）、起動/停止/再起動（`start` / `run` / `stop` / `restart`）、更新（`update`）、ビルド（`build`）、Tailscale Serve（`tailscale`）、LAN HTTPS（`tls`）、状態・ログ（`status` / `logs`）、テスト（`test`）、シンボリックリンク（`link` / `unlink`）、自動起動（`service`）を提供する。

## 4. 非機能要件（NFR）

| 分類 | 要件 |
| --- | --- |
| セキュリティ | パストラバーサル防止、`.git` 直接操作禁止、URL スキーム検証、ディレクトリ削除の多層ガード（完全一致確認・symlink 判定・保護パス・稼働中ブロック）、CA 秘密鍵 `chmod 600` 保護、Tailscale Funnel 禁止、Windows/Hyper-V FW の `Private` プロファイル限定 |
| 耐障害性 | SQLite WAL モード、SSE 連番リプレイ、`EventBus` フックの例外隔離、再起動時の整合、LLM 例外（空メッセージ含む）時の型名フォールバック表示 |
| 互換性 | 既存 SQLite DB の起動時自動マイグレーション（`ALTER TABLE`）、任意のレガシー `TARGET_PROJECT_DIR` 設定との後方互換 |
| パフォーマンス | `EventBatcher` によるトークン／思考デルタのバッチ化、`frontend/dist` 差分ビルド判定、CLI の `.env` 一括読み込み |
| 操作性 | 片手縦画面操作、仮想キーボード非干渉、LAN / Tailscale PWA の視覚的識別、日本語 UI・エラー表示 |
| テスト容易性 | LLM クライアント・Push 送信器を DI 差し替え可能とし、外部 API 不要で全自動テストが完結すること |

## 5. スコープ外（非目標）

- インターネット公開・マルチテナント運用（ユーザー認証 / アカウント管理）
- Tailscale Funnel の自動有効化・利用
- 外部クラウド LLM への依存やソースコードの外部送信
- `PROJECT_BASE_DIR` 外の任意ディレクトリに対するディスク削除
- ネイティブ Android アプリ（Kotlin / APK）の個別開発（PWA で代替）
