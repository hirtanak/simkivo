# LAN からの Web アクセス（HTTPS + ログイン）

[English](README.md)

```
手元の PC ── https://<server>.local:8443 ──▶ server.mjs（Next.js、TLS、IP 制限、セキュリティヘッダ）
  (SIMKIVO_ALLOW の範囲)  http :8080 → https へ転送      │ /api/* を rewrites で中継
                                                          ▼
                                             simkivo-api（127.0.0.1:8000、ログイン必須）
```

| 項目 | 実装 |
|---|---|
| 公開範囲 | Web は 0.0.0.0:8443（http :8080 は https へ転送）。接続元は `SIMKIVO_ALLOW`（既定はループバックのみ。LAN は `local.env` で例えば `127.0.0.1/32,::1/128,192.168.1.0/24` を指定）に限定。API は localhost のみ |
| 暗号化 | ローカル CA が発行したサーバー証明書（ECDSA P-256、TLS 1.2 以上）。SAN はホスト名、`.local` 名、LAN の IP |
| 認証 | ユーザー名とパスワード（scrypt）。署名付きセッション Cookie（HttpOnly、Secure、SameSite=Strict、7 日）。失敗 5 回で 10 分ロック |
| CSRF | 状態を変えるリクエストには `X-SIMKIVO-CSRF` ヘッダが必須（クロスサイトからは付けられない） |
| 分離 | ラン、会話、SSE イベントはログインユーザーのものだけを返す |

## 初回セットアップ（サーバー上）

```bash
cd ~/work/simkivo
uv run simkivo-api user add USERNAME     # パスワードを 2 回入力
scripts/services.sh start               # 証明書がなければ作成し、API と Web を起動
scripts/services.sh status | stop | restart
# infra/web/serve.sh start | stop | restart | status でも同じ設定で起動できる
```

## 手元の PC で CA を信頼する（1 回だけ）

`var/tls/ca.crt`（**ca.key は渡さない**）を手元の PC にコピーして登録する。

- **macOS**：`sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain ca.crt`
- **Windows**：`ca.crt` をダブルクリック →「証明書のインストール」→「ローカル コンピューター」→「信頼されたルート証明機関」
- **iPhone/iPad**：ファイルを AirDrop で送ってプロファイルをインストールし、「設定 → 一般 → 情報 → 証明書信頼設定」で有効にする

その後 `https://<server>.local:8443`（または `https://<server-ip>:8443`）を開く。

## 運用

- 証明書の更新（397 日ごと）：`infra/web/gen-tls.sh` → `infra/web/serve.sh restart`。CA は変わらないので、PC 側の作業は不要
- IP アドレスが変わったら、同じく `gen-tls.sh` で証明書を作り直す
- パスワード変更：`uv run simkivo-api user passwd NAME`（全端末のセッションが無効になる）
- ログ：`var/api.log`、`var/dashboard.log`（serve.sh の場合は `var/web.log`）。拒否した接続元も記録される
