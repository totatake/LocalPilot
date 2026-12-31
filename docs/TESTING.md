# LocalPilot テスト計画・テスト仕様書

## 1. テスト方針

LocalPilot は外部 LLM サーバーや実機ブラウザの Push サービスに依存せず、ローカル環境単体で高速かつ再現性高く検証できるよう設計されています。

- **バックエンド自動テスト（pytest / `pytest-asyncio`）**: `FakeLLMClient` や DI 差し替えの Push 送信器・`tmp_path` の実 Git リポジトリ・ASGI `LifespanManager` を用い、API / DB / セキュリティ / CLI / TLS を網羅的に検証。
- **フロントエンド検証（TypeScript + Vite）**: `tsc --noEmit` 型チェックと `vite build` 本番バンドル生成を実行。
- **シェルスクリプト構文チェック**: `bash -n localpilot` で管理 CLI の構文エラーを検証。
- **実機結合テスト**: Windows 11 + WSL2（`mirrored`）+ Android スマホ実機で、LAN HTTPS・Tailscale Serve・PWA インストール・キーボード操作・ライブプレビューを確認。

---

## 2. 自動テスト構成（8 モジュール）

`backend/tests/` 配下のテストスイート一覧です。

| テストファイル | 主な検証対象 |
| --- | --- |
| `test_agent_sse.py` | `<think>` タグチャンク跨ぎ分離、Plan → 承認 → Execute → Reject → 再試行 → 完了の一連フロー、SSE `Last-Event-ID` 再送復元、サーバー再起動復旧、レガシー DB 自動マイグレーション、`EventBus` フック例外隔離、並列セッション・モデル・圧縮 |
| `test_tools_security.py` | パストラバーサル防止、`.git` 直接アクセス拒否、`list_files` の `.gitignore` 除外、`grep_search`（`rg` 優先＋Python フォールバック）、`read_file` 行範囲＆バイナリ拒否、`edit_file` 一致検証・新規作成、`update_plan`、`run_command` 末尾 N 行トリミング |
| `test_git_checkpoint.py` | Shadow Ref 作成、ワークスペース差分、`.gitignore` 対象ファイルを保持したままのロールバック |
| `test_workspace_features.py` | ANSI 除去・各種フレームワークのポート検知、プロジェクト CRUD と `ALLOWED_PROJECT_ROOTS` 制限、バックグラウンド開発サーバー起動・URL 検知・停止、チェックポイント復元前プレビュー差分、`/api/events` 概要 SSE |
| `test_projects_base_dir.py` | `PROJECT_BASE_DIR` 既定値解決、Git URL 検証・リポジトリ名推測、`/discover`・`/init`（slug 検証・Git 初期化・Shadow Ref 互換）・`/clone`（ローカル bare リポジトリ）、`TARGET_PROJECT_DIR` 未設定起動・レガシー解除、動的 `/manifest.webmanifest`（LAN / TS / カスタム名 / アイコン fallback）・`/sw.js` ヘッダー、**安全なディレクトリ削除 API（`confirm_name` 不一致、traversal、symlink、欠損、稼働中セッション/プレビュー `409`、読み取り専用 `.git/objects` 削除、登録解除 vs 完全削除、`PROJECT_BASE_DIR` 外拒否）** |
| `test_advanced_features.py` | ツール組を分断しない圧縮カットオフ算出、`GET /api/models` の Strata 取得・フォールバック（動的エフェメラルポート使用＋空例外フォールバック確認）、Plan/Execute モデル切替、自動/手動コンテキスト圧縮・抽出型フォールバック、VAPID 鍵生成/再利用・Web Push フック・`404`/`410` 購読削除、`/api/audio/transcribe` `503`・`/api/health` フラグ |
| `test_tls_and_https.py` | 内蔵ローカル CA / サーバー証明書生成・再利用・`--force` 再発行、不正ホスト/ポート拒否、`GET /api/tls/ca.crt` 配信および `PRIVATE KEY` 混入拒否ガード |
| `test_cli_script.py` | `./localpilot help`、差分なし時の高速 no-op `build`、`setup --yes`、`start` / `status` / `logs` / `stop` ライフサイクル、`tailscale` コマンドが絶対に Funnel を呼ばないこと、`tls init`（HTTP+HTTPS 同時待ち受け・`--http-local-only`）・`tls off` |

---

## 3. 実行コマンド

### 一括実行（推奨）

```bash
cd ~/LocalPilot
./localpilot test
```

`./localpilot test` はバックエンドの `pytest -v` とフロントエンドの `npm run build`（`tsc --noEmit && vite build`）を続けて実行します。

### 個別実行

```bash
# バックエンドテストのみ
cd ~/LocalPilot/backend
.venv/bin/pytest -v

# 特定モジュールのみ
.venv/bin/pytest tests/test_projects_base_dir.py -v

# フロントエンド型チェック & ビルド
cd ~/LocalPilot/frontend
npm run build

# 管理 CLI 構文チェック
bash -n ~/LocalPilot/localpilot
```

> **注意**: `test_cli_build_is_fast_noop_when_up_to_date` は `frontend/dist` が最新であることを前提とします。フロントエンドを編集した後は、先に `./localpilot build`（または `frontend/` で `npm run build`）を実行してから `./localpilot test` を実行してください。

---

## 4. テスト実装の規約・注意点

- **外部ネットワーク非依存**: LLM 応答は `tests/conftest.py` の `FakeLLMClient`、Web Push 送信はスタブ関数を DI して検証します。
- **動的エフェメラルポート**: 「接続拒否」テスト（例: `test_models_listing_strata_and_fallback`）では `127.0.0.1:9999` のような固定ポートを使わず、OS から未使用ポートを確保して即座に閉じる方式を使います（別プロセスが偶発的に待ち受けているとフレークするため）。
- **空の例外文字列対策**: `httpx.ConnectTimeout("")` のように `str(exc)` が空文字になる例外があるため、エラー表示ロジックおよびアサーションでは `str(exc).strip() or type(exc).__name__` を前提とします。
- **CLI テストの速度意識**: `localpilot` スクリプトの変更時は `.env` 読み込みや JSON 更新で `python3` を多重起動しないよう注意します（テストタイムアウト防止）。

---

## 5. 実機チェックリスト（Windows 11 + WSL2 + Android）

自動テストでカバーできない OS・ネットワーク・端末固有の挙動を確認します。

- [ ] **Strata 疎通**: WSL2 から `curl -H "Authorization: Bearer <KEY>" http://127.0.0.1:<STRATA_PORT>/v1/models` がモデル一覧を返す
- [ ] **LAN HTTPS 疎通**: Android（Tailscale OFF / AdGuard DNS ON）で `https://<PC固定IP>:8443` が証明書警告なしで開く
- [ ] **平文 HTTP 閉鎖**: `--http-local-only` と TCP `8000` FW ルール削除後、`http://<PC固定IP>:8000` が拒否され、`https://<PC固定IP>:8443` と Tailscale 経由アクセスが引き続き動作する
- [ ] **PWA 識別・スタンドアロン起動**: `LocalPilot LAN`（エメラルド）と `LocalPilot TS`（ブルー）がホーム画面で区別でき、どちらもアドレスバーなしで起動する
- [ ] **仮想キーボード**: チャット入力欄で複数行を入力してもキーボードと入力欄が重ならない
- [ ] **承認・ロールバック**: Plan 承認 → Diff 承認カード → 適用 → `[Diff]` プレビュー → ロールバックが動作する
- [ ] **安全なディレクトリ削除**:
  - ドロワーの「フォルダ選択」で不要フォルダのごみ箱ボタン → 誤った名前では「完全に削除する」が無効 → 正確な名前入力で削除され、一覧から消える
  - 登録済みプロジェクトのごみ箱ボタン → 既定は「登録のみ解除」でディスクに残る／チェック＋フォルダ名入力で両方削除される
- [ ] **ライブプレビュー**: `background: true` 起動の開発サーバーを、LAN 接続時は LAN IP、Tailscale 接続時は TS ホスト名で開いて停止できる
- [ ] **Web Push 通知**: HTTPS 接続で「通知を有効にする」→「テスト通知を送信」が端末に届く
- [ ] **音声入力**: マイクボタンで日本語音声が入力欄へ反映される
