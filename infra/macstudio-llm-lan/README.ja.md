# llm-lan：Mac の Ollama を、許可した LAN のクライアントにだけ公開する

[English](README.md)

Mac で動く Ollama（TCP 11434）を、**LAN 内の許可したクライアント（例：Simkivo サーバー）からだけ**受け付けるようにするコマンド。pf のアンカーで受信だけを制御し、外向きの通信には一切触らない。

## 使い方（Ollama が動く Mac 上）

```bash
sudo llm-lan open            # close するまで公開（再起動後も維持）
sudo llm-lan open 120        # 120 分だけ公開、期限で自動クローズ
sudo llm-lan status
sudo llm-lan close           # localhost 限定に戻す
```

## 動作

| 項目 | open | close |
|---|---|---|
| Ollama の待ち受け | `OLLAMA_HOST=0.0.0.0:11434`（`~/Library/LaunchAgents/local.ollama.plist` を書き換えて再起動） | `127.0.0.1:11434` |
| pf（アンカー `com.apple/910.llm-lan`） | `$ALLOW` からの 11434 を許可、それ以外の受信を拒否 | lo0 以外からの 11434 受信を拒否 |
| 自動処理 | LaunchDaemon `local.llm-lan` が 60 秒ごとに期限切れのクローズと、再起動後の pf ルール再ロードを行う | |

- 設定は `/etc/llm-lan.conf` に書く。
  - `ALLOW`：許可するクライアント（例：`192.168.1.0/24`、または個別のアドレス）。
  - `LLM_USER`：Ollama の LaunchAgent を動かすユーザー（空ならコンソールにログインしているユーザー）。
  - `PAUSE_FLAG`：任意。このファイルがある間は plist だけを書き換え、Ollama を再起動しない（Ollama を意図的に止める別のツールと併用する場合）。
- Ollama には認証がない。公開範囲は pf の `ALLOW` だけで制限する。

## インストール（作業用 Mac から）

```bash
scp -r infra/macstudio-llm-lan USER@MAC_HOST:~/llm-lan
ssh -t USER@MAC_HOST 'sudo sh ~/llm-lan/install.sh && sudo llm-lan open'
```

## ファイル

- `llm-lan` → `/usr/local/sbin/llm-lan`（`/usr/local/bin` にシンボリックリンク）
- `llm-lan.conf` → `/etc/llm-lan.conf`（既にある場合は上書きしない）
- `local.llm-lan.plist` → `/Library/LaunchDaemons/local.llm-lan.plist`
