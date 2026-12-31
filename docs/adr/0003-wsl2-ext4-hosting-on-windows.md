# ADR-0003: Windows 11 環境での WSL2 ext4 ホスティングと mirrored 構成

- **ステータス**: Accepted

## 背景

自宅 PC が Windows 11（Strata 等のローカル LLM が Windows Native 上で動作）の場合、LocalPilot 本体と開発対象リポジトリを Windows Native で動かすか、WSL2（Ubuntu）内で動かすかを選択する必要がありました。

- Windows Native では、`rg` / `bash` / POSIX パス / シェルコマンドの差異によりエージェントのコマンド生成ミスが増えやすく、`chmod` や `systemd --user` 等の運用機能も揃いにくい。
- 一方、WSL2 内で `/mnt/c/...` にリポジトリを置くと I/O 性能が著しく低下し、Git 操作や `node_modules` ビルドが遅くなる。
- また、デフォルトの WSL2 NAT ネットワークでは、LAN 上のスマホから WSL2 内のポートへ直接到達するために `netsh interface portproxy` 等の煩雑な中継設定が必要になる。

## 決定

1. **LLM は Windows Native、LocalPilot と対象リポジトリは WSL2 ext4（`~/...`）で実行する**。
2. **Windows 11 の `.wslconfig` で `networkingMode=mirrored` を採用する**。
   - WSL2 → Windows（Strata の `127.0.0.1:65276`）と、スマホ → WSL2（LocalPilot / ライブプレビュー）の双方がポートプロキシなしで直接疎通する。
3. **受信許可はホスト側 Windows ファイアウォール＋WSL2 向け Hyper-V ファイアウォールの両方に `Private` プロファイル限定で設定する**。

## 結果・トレードオフ

- **メリット**:
  - Linux 互換のシェル・Git・Python・Node.js 環境と高速な ext4 ファイル I/O を得つつ、GPU 推論（Strata）は Windows 側のまま活用できる。
  - `localpilot` 管理 CLI（Bash / `systemd --user`）をそのまま利用できる。
- **トレードオフ**:
  - `mirrored` モードでは通常の Windows ファイアウォールだけでなく Hyper-V ファイアウォール（`VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}'`）のルール追加も必要であり、どちらも管理者権限の PowerShell を要する。
  - 既存プロジェクトが Windows 側ディレクトリにある場合は ext4 側へ移すかクローンする必要がある。
