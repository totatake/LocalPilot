# ADR-0004: 単一プロセス HTTP + LAN HTTPS 同時待ち受けと内蔵ローカル CA

- **ステータス**: Accepted

## 背景

Android スマートフォンで日常的に Tailscale を常時 ON にすると、普段利用している AdGuard DNS が使えなくなる問題がありました。一方で、自宅 LAN の固定 IP に対して平文 HTTP（`http://<LAN_IP>:8000`）でアクセスすると、以下の制約が発生します。

- `chrome://flags/#unsafely-treat-insecure-origin-as-secure` を設定しても、音声入力・クリップボード等の Web API が解放されるだけで、アドレスバーが消えない（スタンドアロン WebAPK として起動できない）。
- Web Push 通知も本物の HTTPS（信頼された証明書）が必須。

また、`mkcert` や `Caddy` などの外部バイナリを別途インストール・常駐させる手順はセットアップを煩雑にします。

## 決定

1. **内蔵ローカル CA & サーバー証明書生成（`tls_manager.py`）**: Python の `cryptography` ライブラリ（既に `webpush` 依存として導入済み）を用い、外部ツールなしでローカル CA（有効期限 10 年）および LAN IP SAN 付きサーバー証明書（有効期限 約 2 年）を生成・管理する。秘密鍵は `backend/data/certs/`（Git 管理外）で `chmod 600` 保護する。
2. **単一プロセス同時待ち受け（`server.py`）**: 1 つのプロセス内で以下 2 つの Uvicorn サーバーを同一 `app` インスタンス（同一 SQLite / `SessionManager` / `EventBus`）で同時稼働させる。
   - HTTP（既定 `8000`）: `tailscale serve` のローカル転送先（LAN HTTPS 確立後は `--http-local-only` で `HOST=127.0.0.1` に限定可能）。
   - HTTPS（既定 `8443`、`HTTPS_ENABLED=true` 時）: 宅内 LAN からの直接アクセス用（`0.0.0.0:8443`）。
3. **安全な CA 公開配布（`GET /api/tls/ca.crt`）**: 証明書本文に `-----BEGIN CERTIFICATE-----` が含まれ、かつ `PRIVATE KEY` を含まないことを検証した上で公開 CA 証明書のみ返す。
4. **Tailscale Funnel は使用しない**: 外出先アクセスは Tailnet 閉域内の `tailscale serve` のみに限定する。

## 結果・トレードオフ

- **メリット**:
  - 外部ツール導入やリバースプロキシ常駐が不要。`./localpilot tls init <LAN_IP>` の 1 コマンドで構築でき、`--http-local-only` + TCP `8000` FW 削除により LAN 上の露出を暗号化ポート `8443` のみに絞れる。
  - 自宅 LAN（Tailscale OFF / AdGuard DNS 維持）と外出先（Tailscale ON）で完全同一のセッション・DB を共有しつつ、両方でスタンドアロン PWA・音声入力・Web Push が動作する。
- **トレードオフ**:
  - Android 端末ごとに 1 回だけユーザー CA 証明書のインストールが必要で、OS 仕様により「ネットワークが監視されている可能性があります」の通知が表示される。
  - PC の LAN IP が変わった場合は `./localpilot tls init <新IP>` によるサーバー証明書の再発行が必要（CA 自体は再利用されるためスマホ側への再登録は不要）。
