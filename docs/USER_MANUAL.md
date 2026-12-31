# LocalPilot ユーザマニュアル

このマニュアルでは、LocalPilot の導入から日常運用、プロジェクト管理・ディレクトリ削除、トラブルシューティングまでを説明します。

---

## 1. 前提環境

- **PC 側**:
  - Windows 11 + WSL2（Ubuntu）を推奨（Linux 環境でも動作）
  - Python 3.12+、Node.js 20+ / npm、Git
  - （推奨）`ripgrep`（`rg`）— 未導入時は Python 正規表現フォールバックが動作
  - Strata 等の OpenAI 互換ローカル LLM サーバー（例: ポート `65276`）
- **スマホ側**: Android スマートフォン + Chrome
- **ネットワーク**:
  - 自宅 LAN（PC に固定 IP を割り当て済み推奨）
  - 外出先利用時: Tailscale（管理画面で **MagicDNS** と **HTTPS Certificates** を有効化。**Funnel は使わないでください**）

---

## 2. 初期セットアップ

### 2.1 かんたんセットアップ（推奨）

```bash
cd ~/LocalPilot
./localpilot setup
./localpilot link    # 任意: ~/.local/bin/localpilot を作成
```

対話形式で `.env` の作成（LLM ポート検知・モデル選択・`PROJECT_BASE_DIR`・`PORT`・Tailscale Serve）、Python/Node 依存導入、`frontend/dist` ビルドまで完了します。

### 2.2 ポートの使い分け

```text
スマホ / PC ブラウザ  ──▶  LocalPilot（8000 / LAN HTTPS 8443）  ──▶  Strata 等の LLM サーバー（例: 65276）
```

Strata のポート（例: `65276`）は `.env` の `LLM_BASE_URL` に設定し、LocalPilot の待ち受けポート（既定 `8000` / HTTPS `8443`）とは別の番号を使います。

### 2.3 Strata の API Key 確認例

```bash
curl -H "Authorization: Bearer <API_KEY>" http://127.0.0.1:65276/v1/models
```

`Invalid API Key` が返る場合は、Strata 側の API Key を `.env` の `LLM_API_KEY` に設定してください。

---

## 3. 自宅 LAN（HTTPS `8443`）＋ 外出先（Tailscale）ハイブリッド運用

普段はスマホの Tailscale を OFF（AdGuard DNS を維持）のまま自宅 LAN から **`https://<PC固定IP>:8443`** でアクセスし、外出先のみ **Tailscale HTTPS** を使う手順です。

### ステップ 1: 内蔵ローカル CA と LAN HTTPS の有効化

```bash
cd ~/LocalPilot
./localpilot tls init <PC固定IP>
./localpilot start
```

証明書・秘密鍵は `backend/data/certs/`（Git 管理外）に作成され、秘密鍵は `chmod 600` で保護されます（CA 約 10 年 / サーバー証明書 約 2 年）。

### ステップ 2: Windows 11 + WSL2（`mirrored`）のファイアウォール設定

Windows の **管理者として実行した PowerShell** で、TCP `8443`（CA 証明書取得前に HTTP を使う場合は一時的に TCP `8000` も）を `Private` プロファイル限定で許可します。

```powershell
# 自宅ネットワークが Private プロファイルであることを確認
Get-NetConnectionProfile

# Windows ファイアウォール（ホスト側）
New-NetFirewallRule -DisplayName "LocalPilot HTTPS (TCP 8443)" `
  -Direction Inbound -Protocol TCP -LocalPort 8443 -Action Allow -Profile Private

# Hyper-V ファイアウォール（WSL2 mirrored 側）
New-NetFirewallHyperVRule -Name "LocalPilot-WSL-8443" `
  -DisplayName "LocalPilot WSL2 HTTPS (TCP 8443)" -Direction Inbound `
  -VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' `
  -Protocol TCP -LocalPorts 8443 -Action Allow -Profiles Private
```

より厳格にしたい場合は、各コマンドに `-RemoteAddress <スマホIP>` / `-RemoteAddresses <スマホIP>` を追加して接続元端末を固定できます。

### ステップ 3: Android への CA 証明書登録（端末ごと 1 回のみ）

1. スマホの Chrome で `http://<PC固定IP>:8000/api/tls/ca.crt`（または警告画面から続行して `https://<PC固定IP>:8443/api/tls/ca.crt`）を開き、`localpilot-ca.crt` をダウンロードします。
2. Android の **「設定 → セキュリティとプライバシー → その他のセキュリティ設定 → 暗号化と認証情報 → 証明書をインストール → CA 証明書」** → **「とにかくインストール」** → `localpilot-ca.crt` を選択します。
3. Chrome で **`https://<PC固定IP>:8443`** を開き、証明書警告なしで表示されることを確認した上で **「アプリをインストール」** を実行します。

> **表示される通知について**: ユーザー CA 証明書をインストールすると Android の仕様で「ネットワークが監視されている可能性があります」と通知されますが、自作ローカル CA のため実害はありません。不要時は「設定 → 信頼できる認証情報 → ユーザー」からいつでも削除できます。

### ステップ 4: 宅内平文 HTTP（`8000`）を閉じる（推奨）

`https://<PC固定IP>:8443` が開けたら、LAN 上の平文 `8000` を閉じて `tailscale serve` 転送用の `127.0.0.1:8000` のみに絞ります。

```bash
# WSL2 側: HOST=127.0.0.1 に変更して再起動
./localpilot tls init <PC固定IP> --http-local-only
```

```powershell
# Windows 側（管理者 PowerShell）: TCP 8000 ルールを削除
Remove-NetFirewallRule -DisplayName "LocalPilot (TCP 8000)"
Remove-NetFirewallHyperVRule -Name "LocalPilot-WSL-8000"
```

### ステップ 5: Tailscale Serve の有効化（外出先用）

```bash
./localpilot tailscale on
```

`.env` に `TAILSCALE_SERVE=true` を設定しておけば、`./localpilot start` 時にも自動反映されます。

### ステップ 6: 2 つの PWA の見分け方と名前変更

接続元に応じてアプリ名とアイコンが自動で切り替わります。

| 接続元 | 既定のアプリ名 | アイコン色 |
| --- | --- | --- |
| 宅内 LAN（プライベート IP 等） | `LocalPilot LAN` | エメラルド＋アンバー点 |
| Tailscale（`.ts.net` / `100.64.0.0/10` 等） | `LocalPilot TS` | ブルー＋グリーン点 |
| `localhost` 等 | `LocalPilot` | ブルー＋グリーン点 |

- 名前を変更したい場合は `.env` に `PWA_NAME_LAN` / `PWA_NAME_TAILSCALE` / `PWA_NAME` を設定して `./localpilot restart` を実行します。
- **すでにインストール済みの PWA** に新名称・新アイコンを反映する場合は、ホーム画面から既存アプリを一度アンインストールし、各 URL から再インストールしてください（Android WebAPK キャッシュ仕様）。

---

## 4. 画面の使い方（4 タブ UI）

### `[Chat]` タブ
- 指示文を入力して送信すると、Plan モードで調査・計画作成が始まります。
- マイクボタンから音声入力（`ja-JP` / `en-US`）を利用できます。
- 編集（`edit_file`）やコマンド実行（`run_command`）の前には承認カードが表示されます。
  - **Approve**: チェックポイント作成後に実行します。
  - **Reject**: 任意で差し戻し理由を入力して LLM に修正を促せます。
- 開発サーバーが `background: true` で起動すると、ライブプレビューカード（「プレビューを開く」「URL コピー」「停止」）が表示されます。アクセス中のホスト名（LAN IP / Tailscale ホスト名）を自動で優先して開きます。
- ステップ上限などで `ERROR` 停止したときは、エラーバナー上の **「続きを実行（Execute 再開）」**（Plan 中に止まった場合は **「調査・計画を再開（Plan 再開）」**）で、計画承認をやり直さずワンタップで再開できます。ステップ上限超過時は **「上限を変更」** ボタンから設定モーダルを開けます。

### `[Plan / Tasks]` タブ
- エージェントが作成した `implementation_plan.md` の内容を確認できます。
- 内容に問題がなければ **「計画を承認して実装開始」** をタップして Execute モードへ移行します。

### `[Diff]` タブ
- 現在の `git diff`（新規未追跡ファイル含む）をシンタックスハイライト・デュアル行番号・ハンク折りたたみ付きで確認できます。
- チェックポイント一覧から **復元前変更プレビュー** を確認した上で、ワンタップでロールバックできます（ロールバック直前にも自動でセーフティチェックポイントが作成されます）。

### `[Terminal]` タブ
- `run_command` の実行履歴・終了コード・フル出力を確認できます。
- 稼働中のバックグラウンド開発サーバーの確認・プレビュー起動・停止も行えます。

### 設定モーダル（ヘッダー右）
- **モデル動的切り替え**: Strata の `/models` から取得した一覧で Execute 用 / Plan 用モデルをセッション単位に切替。
- **エージェント実行上限（最大ステップ数）**: 1 回の実行ループで許容するツール呼び出し回数（既定 `80`、1〜500）をセッション単位に変更・既定値リセット可能。プリセット（`30` / `80` / `150` / `既定`）も利用できます。
- **コンテキスト圧縮**: 推定文字数・要約内容の確認と **「今すぐ圧縮」** 実行。
- **Web Push 通知**: **「通知を有効にする」** → **「テスト通知を送信」**（HTTPS 必須）。

---

## 5. プロジェクト管理と安全なディレクトリ削除

ヘッダー左のレイヤーボタンから `WorkspaceDrawer` を開き、プロジェクトや並列セッションを管理できます。

### 5.1 プロジェクトの追加
1. **新規作成**: `PROJECT_BASE_DIR` 配下に新しいフォルダを作成します（既定で `git init -b main`・初期 `README.md` / `.gitignore`・初回コミットを実施）。
2. **フォルダ選択**: `PROJECT_BASE_DIR` 直下の既存フォルダを一覧検出し、ワンタップで登録できます（絶対パスの直接指定も可能）。
3. **Git Clone**: `https://` / `http://` / `ssh://` / SCP 形式 URL から `PROJECT_BASE_DIR` 配下へクローンして登録します。

### 5.2 プロジェクトの登録解除とディスク上のフォルダ完全削除

誤削除を防ぐため、必ず確認モーダルが表示されます。

#### パターン A: 登録済みプロジェクト一覧のごみ箱ボタンから
- **既定（安全）**: 「**登録のみ解除**」が選択されており、LocalPilot 上の一覧から外れるだけでディスク上のファイルは残ります。
- **ディスクからも完全削除したい場合**:
  1. モーダル内の危険操作チェックボックス（ディスク削除）を ON にします。
  2. 表示される入力欄に**対象フォルダ名を完全一致で入力**します。
  3. ボタンが「**完全に削除する**」に切り替わり、有効化されたら実行します。

#### パターン B: 「フォルダ選択」タブ（未登録フォルダを含む）のごみ箱ボタンから
- 確認モーダルに**対象フォルダ名を完全一致で入力**すると「**完全に削除する**」ボタンが有効になります。
- 登録済みフォルダをここから削除した場合は、DB 登録も同時に解除されます。

> **削除できないケース（安全ガード）**:
> - `PROJECT_BASE_DIR` 直下ではないディレクトリ（`PROJECT_BASE_DIR` 外の登録済みプロジェクトは「登録のみ解除」のみ可能）
> - シンボリックリンク
> - システムディレクトリ・ホームディレクトリ・LocalPilot リポジトリ本体・データ領域・`TARGET_PROJECT_DIR`・`ALLOWED_PROJECT_ROOTS` 外
> - 実行中セッションまたは稼働中バックグラウンドプレビューが残っているディレクトリ（先に停止してください）

---

## 6. 管理 CLI（`./localpilot`）クイックリファレンス

| コマンド | 説明 |
| --- | --- |
| `./localpilot setup [--yes]` | 対話セットアップ（`.env`、LLM 検知、依存、ビルド、Tailscale Serve） |
| `./localpilot start [--fg] [--tailscale] [--rebuild]` | 差分ビルド後にバックグラウンド起動（`up` も可） |
| `./localpilot run [--tailscale] [--rebuild]` | フォアグラウンド起動 |
| `./localpilot stop [--tailscale-off]` | サーバー停止（任意で Tailscale Serve も解除） |
| `./localpilot restart [--tailscale] [--rebuild]` | 再起動 |
| `./localpilot update [--no-restart]` | `git pull --ff-only` → 依存更新 → 差分時ビルド → 稼働中なら再起動 |
| `./localpilot build [--force]` | `frontend/dist` 差分ビルド（`--force` で強制） |
| `./localpilot tls init <LAN_IP> [--port N] [--http-local-only] [--force-ca]` | 内蔵ローカル CA・LAN HTTPS 設定 |
| `./localpilot tls status` / `off` | LAN HTTPS 状態確認 / 無効化 |
| `./localpilot tailscale on` / `off` / `status` | Tailscale Serve 管理（Funnel 不使用） |
| `./localpilot status` | PID・ヘルスチェック・モデル接続・LAN HTTPS・Tailscale Serve 状態 |
| `./localpilot logs [-f]` | サーバーログ表示（`-f` で追従） |
| `./localpilot test` | バックエンド `pytest` ＋ フロントエンドビルド一括実行 |
| `./localpilot link` / `unlink` | `~/.local/bin/localpilot` シンボリックリンク管理 |
| `./localpilot service install` / `uninstall` / `status` | WSL2 `systemd --user` 自動起動登録管理 |

---

## 7. トラブルシューティング

| 症状 | 原因と対処 |
| --- | --- |
| `Invalid API Key`（Strata 接続時） | `.env` の `LLM_API_KEY` に Strata 側で設定した API Key を記入する。 |
| 起動時にポート衝突 | `LLM_BASE_URL` のポート（例: `65276`）と LocalPilot 自身の `PORT`（例: `8000`）に同じ値を指定していないか確認する。 |
| `New-NetFirewallRule` で `Windows System Error 5` | PowerShell が通常権限で開かれている。**管理者として実行**してから再実行する。 |
| WSL2 `mirrored` なのにスマホから LAN IP に繋がらない | Windows FW だけでなく **Hyper-V ファイアウォール**（`VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}'`）の受信許可も必要。自宅 Wi-Fi が `Private` プロファイルかも確認する。 |
| Chrome で「このアプリはインストールできません」 / アドレスバーが消えない | 平文 HTTP や `chrome://flags/#unsafely-treat-insecure-origin-as-secure` では WebAPK スタンドアロン起動にならない。`./localpilot tls init <PC固定IP>` または `./localpilot tailscale on` の `https://` URL を使う。 |
| PWA 名・アイコンを変更しても反映されない | Android の WebAPK キャッシュ仕様のため、一度アンインストールしてから再インストールする。 |
| PC の固定 IP を変更した | `./localpilot tls init <新IP>` を再実行してサーバー証明書を更新し、`./localpilot restart`（CA 自体は再利用されるためスマホ側への証明書再登録は不要）。 |
| `Exceeded maximum agent steps (...)` で停止 | 既存ファイルや履歴は保持されています。エラーバナーの **「続きを実行（Execute 再開）」** でそのまま再開できます。恒常的に増やす場合は設定モーダルの「エージェント実行上限（最大ステップ数）」または `.env` の `MAX_AGENT_STEPS`（既定 `80`）を変更してください。 |
| フォルダ削除で `409` が出る | 対象ディレクトリで実行中セッションまたはバックグラウンドプレビューが稼働中。停止してから再実行する。 |
| 不要な LAN HTTPS を戻したい | `./localpilot tls off` を実行し、管理者 PowerShell で `Remove-NetFirewallRule -DisplayName "LocalPilot HTTPS (TCP 8443)"` と `Remove-NetFirewallHyperVRule -Name "LocalPilot-WSL-8443"` を実行する。 |

## 大きなコンテキストウィンドウを活用する

既定では保守的な値(圧縮しきい値 24,000 文字、`read_file` 200 行など)で動作します。
長コンテキストのモデル(例: 512K トークン)を使う場合は `.env` に窓サイズを設定します。

```
LLM_CONTEXT_WINDOW_TOKENS=524288
```

- 圧縮しきい値 = 窓 × 約3文字/トークン × `CONTEXT_COMPRESS_WINDOW_RATIO`(既定 0.6)。512K なら約 94 万文字。
- `read_file` / `list_files` / `grep_search` の既定件数と `run_command` の末尾行数は、窓 32K あたり ×1(最大 ×16)で拡大。
- `CONTEXT_COMPRESS_CHAR_THRESHOLD` を明示した場合はそちらが優先されます。
- `LLM_TIMEOUT_SEC` の既定は 600 秒。履歴が大きいと先頭処理が遅くなるため、必要なら延ばしてください。
- サーバー側(Strata)の n_ctx が実際に同じ値かも確認してください。VRAM と速度のトレードオフがあります。
