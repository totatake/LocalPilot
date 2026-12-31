# Architecture Decision Records (ADR)

LocalPilot の主要なアーキテクチャおよび運用設計上の意思決定を記録します。

| ADR | タイトル | ステータス |
| --- | --- | --- |
| [0001](0001-background-asyncio-and-sqlite-sse.md) | バックグラウンド `asyncio.Task` 実行と SQLite 永続化・統一 SSE | Accepted |
| [0002](0002-git-shadow-refs-for-checkpoints.md) | チェックポイント管理における Git Shadow Ref の採用 | Accepted |
| [0003](0003-wsl2-ext4-hosting-on-windows.md) | Windows 11 環境での WSL2 ext4 ホスティングと mirrored 構成 | Accepted |
| [0004](0004-single-process-dual-http-https-and-local-ca.md) | 単一プロセス HTTP + LAN HTTPS 同時待ち受けと内蔵ローカル CA | Accepted |
| [0005](0005-origin-aware-pwa-manifest-and-safe-dir-deletion.md) | 接続元識別 PWA マニフェストと安全なディレクトリ削除ガード | Accepted |

## 記載方針

- 各 ADR は「背景（Context）」「決定（Decision）」「結果・トレードオフ（Consequences）」の 3 部構成とします。
- 設計方針を大きく変更する場合は既存 ADR を書き換えず、新規 ADR を追加して旧 ADR のステータスを `Superseded by XXXX` に更新します。
