# ADR-0005: 接続元識別 PWA マニフェストと安全なディレクトリ削除ガード

- **ステータス**: Accepted

## 背景

1. **PWA 識別の課題**: 宅内 LAN HTTPS（`https://<LAN_IP>:8443`）と外出先 Tailscale HTTPS（`https://<host>.ts.net`）はオリジンが異なるため、Android にそれぞれ別の PWA をインストールできる。しかしどちらも同じアプリ名・同じアイコンだと、ホーム画面上で区別がつかない。
2. **ディレクトリ削除の課題**: UI から `PROJECT_BASE_DIR` 配下に作成した新規リポジトリやクローン済みフォルダが不要になっても、従来の「プロジェクト削除」は DB 登録の解除のみであり、ディスク上の不要ディレクトリをスマホから片付けられなかった。一方、不用意な削除 API はパストラバーサル・シンボリックリンク経由の外部削除・稼働中データ破損の重大リスクを伴う。

## 決定

### A. 接続元識別 PWA マニフェスト
- `/manifest.webmanifest` を静的配信から動的応答へ切り替え、リクエストヘッダー（`X-Forwarded-Host` / `Tailscale-User-Login` / `Host`）から接続元を判定してアプリ名・アイコンを出し分ける。
  - LAN（プライベート IP / `.local` 等）: `LocalPilot LAN` + エメラルド系アイコン
  - Tailscale（`.ts.net` / `100.64.0.0/10` 等）: `LocalPilot TS` + ブルー系アイコン
  - その他（`localhost` 等）: `LocalPilot` + ブルー系アイコン
- `.env` の `PWA_NAME` / `PWA_NAME_LAN` / `PWA_NAME_TAILSCALE` で上書き可能とし、レスポンスには `Cache-Control: no-cache` と `Vary: Host` を付与。`sw.js` の `APP_SHELL` からは `/manifest.webmanifest` を除外する。

### B. 安全なディレクトリ削除ガード
- **既存 API の後方互換維持**: `DELETE /api/projects/{project_id}` は既定（`delete_files=false`）では従来どおり DB 登録のみ解除する。ディスク削除は `delete_files=true&confirm_name=<folder>` を明示した場合のみ実行する。
- **未登録・登録済み両対応エンドポイント**: `POST /api/projects/directories/delete` を追加し、検出一覧から未登録フォルダも削除可能とする（登録済みであれば同時に DB からも解除）。
- **多層ガード**:
  1. `confirm_name` の対象フォルダ名との完全一致検証（UI 確認モーダルでも手入力必須）
  2. `_SLUG_RE` 検証（`..`・`/`・`.` 始まり・`.git` 等を拒否）
  3. **`raw_target.is_symlink()` を `resolve()` より前に判定**し、シンボリックリンクは一切削除不可
  4. `PROJECT_BASE_DIR` 直下の実ディレクトリのみ許可し、システムディレクトリ・ホーム・LocalPilot リポジトリ本体・`DATA_DIR`・`DATABASE_PATH`・`TARGET_PROJECT_DIR`・`ALLOWED_PROJECT_ROOTS` 外を拒否
  5. 対象パスに紐づく実行中セッションまたは稼働中バックグラウンドプレビューがあれば `409 Conflict` で拒否
  6. プロジェクト単位 `asyncio.Lock` 配下で削除し、`shutil.rmtree(..., onexc=_on_rm_error)` により `.git/objects/*` 等の読み取り専用ファイルも確実に削除

## 結果・トレードオフ

- **メリット**:
  - スマホのホーム画面上で宅内用・外出先用 PWA を即座に識別できる。
  - スマホから安全に不要ディレクトリを整理でき、誤操作や外部ファイル破壊を構造的に防げる。
- **トレードオフ**:
  - すでにインストール済みの PWA へ新名称・新アイコンを反映するには、Android WebAPK キャッシュ仕様上アンインストール＆再インストールが必要。
  - `PROJECT_BASE_DIR` 外へ登録したプロジェクトは安全のため UI からのディスク削除対象外（DB 登録解除のみ可能）とする。
