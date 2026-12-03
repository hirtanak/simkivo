# Security policy / セキュリティポリシー

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Use GitHub's private vulnerability reporting instead: the repository's **Security** tab → **Report a vulnerability**. Include the affected version, how to reproduce it and the impact you expect. You will get a reply as soon as possible. This is a personal project, so there is no guaranteed response time.

Only the latest release (currently 0.1.x) receives fixes.

## Security model

Simkivo is designed for a **trusted internal network**, for example a lab or company LAN or a VPN. It is not hardened for direct exposure to the Internet.

| Area | What Simkivo does | What you must do |
|---|---|---|
| Network | The dashboard accepts connections only from `SIMKIVO_ALLOW` (loopback by default). The API listens on 127.0.0.1 only | Keep the API on loopback; allow only the clients that need access; put a VPN in front for remote use |
| Transport | HTTPS with a local CA (ECDSA P-256, TLS 1.2+) | Install only `ca.crt` on clients; keep `ca.key` on the server |
| Login | scrypt password hashes; signed session cookie (HttpOnly, Secure, SameSite=Strict, 7 days); 5 failed logins lock a source out for 10 minutes; no self sign-up | Give each person their own login and a strong password |
| CSRF | State-changing requests need the `X-SIMKIVO-CSRF` header | – |
| Data separation | Users see only their own runs, chats and events | – |
| Clusters | SSH key authentication; host-key checking on by default; no secrets in `clusters.yaml` | Use dedicated keys; keep `strict_host_key: true` for real clusters |
| LLM | Job submission and cancellation always stop for user approval; tool arguments are validated against JSON Schema | Do not expose Ollama (no authentication) beyond the server |
| Local data | `var/` (database, session key, TLS keys, results) and `local.env` are excluded from Git | Back them up; do not share them |

Known limitations: there are no per-user cluster permissions (every user can use every configured cluster), and LLM prompt injection through text the assistant reads cannot be ruled out. See the README's "Status and known limitations".

---

## 脆弱性の報告

セキュリティの問題は、**公開の Issue には書かないでください**。GitHub の非公開の脆弱性報告を使ってください（リポジトリの **Security** タブ → **Report a vulnerability**）。影響するバージョン、再現手順、想定される影響を書いてください。できるだけ早く返信しますが、個人のプロジェクトなので、返信までの期間は保証できません。

修正の対象は最新のリリース（現在は 0.1.x）だけです。

## セキュリティの考え方

Simkivo は**信頼できる社内ネットワーク**（研究室や会社の LAN、VPN など）での利用を前提にしています。インターネットへの直接公開に耐える作りではありません。

| 分野 | Simkivo が行うこと | 利用者が行うこと |
|---|---|---|
| ネットワーク | Dashboard は `SIMKIVO_ALLOW`（既定はループバックのみ）からの接続だけを受け付ける。API は 127.0.0.1 でのみ待ち受ける | API はループバックのままにする。必要なクライアントだけを許可する。外部から使う場合は VPN を前に置く |
| 通信 | ローカル CA による HTTPS（ECDSA P-256、TLS 1.2 以上） | クライアントに登録するのは `ca.crt` だけ。`ca.key` はサーバーから出さない |
| ログイン | パスワードは scrypt でハッシュ化。署名付きセッション Cookie（HttpOnly、Secure、SameSite=Strict、7 日）。ログインに 5 回失敗すると、その接続元を 10 分間ロック。利用者が自分で登録する機能は無い | 一人ずつ別のログインを作り、強いパスワードにする |
| CSRF | 状態を変えるリクエストには `X-SIMKIVO-CSRF` ヘッダが必須 | – |
| データの分離 | 各ユーザーには自分のラン・会話・イベントだけが見える | – |
| クラスタ | SSH の鍵認証。ホスト鍵の確認は既定で有効。`clusters.yaml` に秘密情報は書かない | 専用の鍵を使う。実クラスタでは `strict_host_key: true` のままにする |
| LLM | ジョブの投入とキャンセルは必ずユーザーの承認で止まる。ツールの引数は JSON Schema で検証する | Ollama（認証なし）をサーバー以外に公開しない |
| ローカルのデータ | `var/`（DB、セッション鍵、TLS の鍵、結果）と `local.env` は Git の対象外 | バックアップし、他人と共有しない |

既知の制限：ユーザーごとのクラスタ権限はありません（ログインしたユーザーは、登録されたすべてのクラスタを使えます）。また、アシスタントが読むテキストを通じた LLM への誘導攻撃（プロンプトインジェクション）の可能性は否定できません。README の「現状と既知の制限」を参照してください。
