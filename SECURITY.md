# Security policy / セキュリティポリシー

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Use GitHub's private vulnerability reporting instead: the repository's **Security** tab → **Report a vulnerability**. Include the affected version, how to reproduce it and the impact you expect. You will get a reply as soon as possible. This is a personal project, so there is no guaranteed response time.

Only the latest release (currently 0.9.x) receives fixes.

## Security model

Simkivo is designed for a **trusted internal network**, for example a lab or company LAN or a VPN. It is not hardened for direct exposure to the Internet.

| Area | What Simkivo does | What you must do |
|---|---|---|
| Network | The dashboard accepts connections only from `SIMKIVO_ALLOW` (loopback by default). The API listens on 127.0.0.1 only | Keep the API on loopback; allow only the clients that need access; put a VPN in front for remote use |
| Transport | HTTPS with a local CA (ECDSA P-256, TLS 1.2+) | Install only `ca.crt` on clients; keep `ca.key` on the server |
| Login | scrypt password hashes; signed session cookie (HttpOnly, Secure, SameSite=Strict; 7 days, 12 hours after single sign-on); 5 failed logins lock a source out for 10 minutes; no self sign-up | Give each person their own login and a strong password |
| CSRF | State-changing requests need the `X-SIMKIVO-CSRF` header | – |
| Data separation | Users see only their own runs, chats and events | – |
| Clusters | SSH key authentication; host-key checking on by default; no secrets in `clusters.yaml` | Use dedicated keys; keep `strict_host_key: true` for real clusters |
| Azure (cloud servers) | Nothing is created before a priced plan is approved. Each server gets its own resource group, a new SSH key and admin password (owner-only files in `var/cloud/<server>/`, never reused, never returned by the API; the password reaches the VM only over SSH stdin). The CycleCloud VM's HTTPS and SSH are open only to the address you give; cluster nodes have no public IP and are reached through it. Node host keys are recorded on first contact, read through the CycleCloud VM | The CycleCloud VM's managed identity gets Contributor, Storage Account Contributor and Storage Blob Data Contributor on the **whole subscription** (as Microsoft's CycleCloud Workspace for Slurm does): use a dedicated subscription if that is too broad. Only administrators create billed resources with the server's `az login`, but a run submitted to a stopped cluster starts it: restrict each cluster to the people who may spend its money. Stop or delete servers you do not use |
| Single sign-on and sharing | OIDC Authorization Code with PKCE; ID tokens verified (provider keys, issuer, audience, expiry, nonce); unverified emails ignored; sign-in limited by email domain or group. Studies are private to their owner unless shared with users or groups as viewer or editor; chats stay private unless their owner shares one, read-only. Access is checked in one place for every study, run and chat endpoint and for the live event stream | Restrict sign-in to your domain or groups; keep `SIMKIVO_AUTH=both` only while you need a local emergency login; review who studies are shared with (Share panel) |
| Browser terminal | Off unless `SIMKIVO_TERMINAL=on`, and only for the logins in `SIMKIVO_TERMINAL_USERS`. A session needs a one-time ticket (CSRF-protected, 30 s), the session cookie and a same-origin WebSocket; only allowed clients reach it. Host keys are checked; no agent, port or X11 forwarding. Idle and total time limits, per-user and total session limits; closed when the login or the access to the cluster ends. On clusters switched to personal accounts, a terminal is the person's own Linux account: one key per person (`var/terminal/keys/`, owner-only, never returned by the API), a login test before first use, no fallback to the shared account, read-only access to the person's own runs. On Azure clusters Simkivo makes these accounts (no `sudo`, one cluster at a time) and closes them, sessions included, when access ends. Every session is logged and its input and output recorded (owner-only files, kept `SIMKIVO_TERMINAL_RECORD_DAYS` days) | Use personal accounts (the default on new Azure clusters; switch the others). On a cluster without them, list only people who may administer the cluster: they get its admin user, which can `sudo`, and the cluster cannot tell them apart. Recordings may contain anything typed, including passwords: protect `var/terminal/` |
| API tokens and MCP | Tokens are random 256-bit secrets; only their SHA-256 is stored; scopes (read / write / admin), expiry, per-token rate limit, revocation. A token acts as its user and can never do more; it cannot make tokens, approve or reject approval cards, open terminals or sign in. The MCP server needs a token, refuses other origins and never runs cluster work itself: such requests become approval cards in the dashboard. Every change, sign-in and MCP call is in the audit trail | Give tools `read` tokens unless they must propose runs; short expiry; revoke tokens you no longer use; review the Audit page |
| Logs | JSON Lines in `var/log/` (owner-only) with secrets masked (passwords, tokens, keys, cookies); conversations are not logged unless `SIMKIVO_LOG_LLM_CONTENT=1` | Protect `var/log/` and `var/backup/` like the database |
| LLM | Job submission and cancellation always stop for user approval; tool arguments are validated against JSON Schema; cloud APIs (Claude, OpenAI) are refused unless `SIMKIVO_LLM_MODE` is `online` or `hybrid` | Do not expose Ollama (no authentication) beyond the server; keep API keys in `local.env` (mode 600) |
| Local data | `var/` (database, session key, TLS keys, results) and `local.env` are excluded from Git | Back them up; do not share them |

Known limitations: clusters are open to every signed-in user until they are restricted (Clusters page, **Access**), runs are submitted by the cluster's shared account, a person who opened a run's terminal with a personal account can pass through that account's home (by design, see docs/SETUP.md: world-readable files there can be opened by path), and LLM prompt injection through text the assistant reads cannot be ruled out. See the README's "Status and known limitations".

---

## 脆弱性の報告

セキュリティの問題は、**公開の Issue には書かないでください**。GitHub の非公開の脆弱性報告を使ってください（リポジトリの **Security** タブ → **Report a vulnerability**）。影響するバージョン、再現手順、想定される影響を書いてください。できるだけ早く返信しますが、個人のプロジェクトなので、返信までの期間は保証できません。

修正の対象は最新のリリース（現在は 0.9.x）だけです。

## セキュリティの考え方

Simkivo は**信頼できる社内ネットワーク**（研究室や会社の LAN、VPN など）での利用を前提にしています。インターネットへの直接公開に耐える作りではありません。

| 分野 | Simkivo が行うこと | 利用者が行うこと |
|---|---|---|
| ネットワーク | Dashboard は `SIMKIVO_ALLOW`（既定はループバックのみ）からの接続だけを受け付ける。API は 127.0.0.1 でのみ待ち受ける | API はループバックのままにする。必要なクライアントだけを許可する。外部から使う場合は VPN を前に置く |
| 通信 | ローカル CA による HTTPS（ECDSA P-256、TLS 1.2 以上） | クライアントに登録するのは `ca.crt` だけ。`ca.key` はサーバーから出さない |
| ログイン | パスワードは scrypt でハッシュ化。署名付きセッション Cookie（HttpOnly、Secure、SameSite=Strict。期限は 7 日、シングルサインオンでは 12 時間）。ログインに 5 回失敗すると、その接続元を 10 分間ロック。利用者が自分で登録する機能は無い | 一人ずつ別のログインを作り、強いパスワードにする |
| CSRF | 状態を変えるリクエストには `X-SIMKIVO-CSRF` ヘッダが必須 | – |
| データの分離 | 各ユーザーには自分のラン・会話・イベントだけが見える | – |
| クラスタ | SSH の鍵認証。ホスト鍵の確認は既定で有効。`clusters.yaml` に秘密情報は書かない | 専用の鍵を使う。実クラスタでは `strict_host_key: true` のままにする |
| Azure（クラウドサーバー） | 料金付きのプランを承認するまで何も作らない。サーバーごとに専用のリソースグループ、新しい SSH 鍵と管理者パスワードを作る（`var/cloud/<サーバー>/` に所有者だけが読める形で保存。再利用せず、API からは返さない。パスワードは SSH の stdin でだけ VM に渡す）。CycleCloud VM の HTTPS と SSH は指定したアドレスにだけ開く。クラスタのノードにはパブリック IP がなく、CycleCloud VM 経由で接続する。ノードのホスト鍵は初回接続時に CycleCloud VM 経由で読んで記録する | CycleCloud VM のマネージド ID には**サブスクリプション全体**の共同作成者・ストレージ アカウント共同作成者・ストレージ BLOB データ共同作成者を付ける（Microsoft の CycleCloud Workspace for Slurm と同じ）。広すぎる場合は専用のサブスクリプションを使う。サーバーの `az login` で課金されるリソースを作れるのは管理者だけだが、停止中のクラスタにランを投入するとクラスタが起動する。クラスタごとに、費用を任せられる人だけが使えるように制限する。使わないサーバーは停止か削除する |
| シングルサインオンと共有 | OIDC の Authorization Code + PKCE。ID トークンを検証（ID 基盤の鍵、発行者、宛先、期限、nonce）。確認されていないメールは使わない。メールのドメインやグループでログインを絞る。スタディは共有しない限り所有者だけのもので、ユーザーやグループに閲覧・編集で共有できる。会話は所有者が共有したものだけを読み取り専用で見せる。スタディ・ラン・会話の全 API とライブのイベント配信で、同じ一箇所で権限を確認する | ログインは自分のドメインやグループに絞る。`SIMKIVO_AUTH=both` はローカルの非常用ログインが必要な間だけにする。誰と共有しているかを Share パネルで見直す |
| ブラウザのターミナル | `SIMKIVO_TERMINAL=on` のときだけ、`SIMKIVO_TERMINAL_USERS` のログインだけが使える。セッションには使い捨ての接続券（CSRF 対策付き、30 秒）、セッション Cookie、同一オリジンの WebSocket が必要で、許可されたクライアントからしか届かない。ホスト鍵を確認する。エージェント・ポート・X11 の転送はしない。アイドルと合計の時間制限、1 人あたり・全体の同時数の上限があり、ログインが終わるか、クラスタを使う権限がなくなると切断する。本人のアカウントに切り替えたクラスタでは、ターミナルは本人の Linux アカウントになる。鍵は 1 人に 1 組（`var/terminal/keys/`、所有者だけが読める。API からは返さない）で、使う前にログインを試し、共有アカウントに自動で切り替えることはなく、自分のランは読み取りだけできる。Azure のクラスタでは Simkivo がアカウントを作り（`sudo` なし、クラスタごとに許可）、権限がなくなるとセッションごと閉じる。すべてのセッションを記録し、入出力も保存する（所有者だけが読めるファイル、`SIMKIVO_TERMINAL_RECORD_DAYS` 日間） | 本人のアカウントを使う（新しい Azure のクラスタでは既定。ほかは切り替える）。使わないクラスタでは、クラスタを管理してよい人だけを載せる（`sudo` できる管理ユーザーになり、クラスタ側では区別できない）。記録には入力したもの（パスワードを含む）が残り得るので、`var/terminal/` を守る |
| API トークンと MCP | トークンは 256 ビットの乱数で、保存するのは SHA-256 だけ。scope（read / write / admin）、有効期限、トークンごとの回数制限、失効。トークンはそのユーザーとして動き、それ以上のことはできない。トークンの作成、承認カードの承認・却下、ターミナル、ログインはできない。MCP サーバーはトークンが必須で、別のオリジンを拒否し、クラスタの作業を自分では実行しない（ダッシュボードの承認カードになる）。すべての変更、ログイン、MCP の呼び出しを監査ログに残す | ランを提案させる必要がなければ `read` のトークンを渡す。有効期限は短くする。使わないトークンは失効させる。Audit 画面を見直す |
| ログ | `var/log/` の JSON Lines（所有者だけが読める）。秘密情報（パスワード、トークン、鍵、Cookie）はマスク。会話の本文は `SIMKIVO_LOG_LLM_CONTENT=1` にしない限り残さない | `var/log/` と `var/backup/` は DB と同じように守る |
| LLM | ジョブの投入とキャンセルは必ずユーザーの承認で止まる。ツールの引数は JSON Schema で検証する。クラウドの API（Claude・OpenAI）は `SIMKIVO_LLM_MODE` が `online` か `hybrid` でなければ使わない | Ollama（認証なし）をサーバー以外に公開しない。API キーは `local.env`（権限 600）に置く |
| ローカルのデータ | `var/`（DB、セッション鍵、TLS の鍵、結果）と `local.env` は Git の対象外 | バックアップし、他人と共有しない |

既知の制限：クラスタは、制限するまでログインした全員が使えます（Clusters 画面の **Access**）。ランはクラスタの共有アカウントで投入します。本人のアカウントでランのターミナルを開いた人は、共有アカウントのホームを通過できます（仕様。全員が読める権限のファイルは、パスを知っていれば開けます。docs/SETUP.ja.md を参照）。また、アシスタントが読むテキストを通じた LLM への誘導攻撃（プロンプトインジェクション）の可能性は否定できません。README の「現状と既知の制限」を参照してください。
