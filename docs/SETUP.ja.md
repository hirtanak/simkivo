# Simkivo セットアップガイド

[English version](SETUP.md)

Simkivo をゼロから構築する手順です。構成は次の 3 つです。

- Dashboard と API を動かすサーバー 1 台
- SSH で接続する HPC クラスタ（1 台以上）
- Chat 用のローカル LLM（Ollama、任意）

以下のアドレス・ユーザー名・ホスト名はすべて例です。自分の環境の値に置き換えてください。

## 1. 構成図

```mermaid
flowchart LR
  subgraph clients["クライアント PC（ブラウザ）"]
    B["ブラウザ"]
  end
  subgraph server["Simkivo サーバー"]
    W["Dashboard<br/>server.mjs（Next.js）<br/>HTTPS :8443、HTTP :8080 → HTTPS<br/>接続元 IP 制限"]
    A["API（FastAPI）<br/>127.0.0.1:8000<br/>SQLite、結果、ケース作成<br/>（CadQuery、MeshNavo、VTK）"]
    W -- "/api/*（ループバック）" --> A
  end
  subgraph llm["LLM ホスト（任意）"]
    O["Ollama :11434"]
  end
  subgraph hpc["HPC クラスタ"]
    L["ログインノード<br/>Slurm または PBS<br/>OpenFOAM、Open MPI、OpenCourant"]
    C["計算ノード"]
    L --> C
  end
  subgraph cloud["クラウドの管理 API（任意）"]
    P["AWS ParallelCluster"]
    Q["Azure CycleCloud REST"]
  end
  B -- "HTTPS :8443" --> W
  A -- "HTTP :11434" --> O
  A -- "SSH :22（鍵認証）<br/>投入・監視・転送" --> L
  A -- "HTTPS" --> P
  A -- "HTTPS" --> Q
```

テキスト版：

```
ブラウザ ──HTTPS :8443──▶ Dashboard（server.mjs）──ループバック──▶ API 127.0.0.1:8000 ──SSH :22──▶ クラスタのログインノード ──▶ 計算ノード
                          TLS、IP 制限、ログイン              SQLite、結果、       ──HTTP :11434──▶ Ollama（任意）
                                                              ケース作成           ──HTTPS──▶ ParallelCluster / CycleCloud（任意）
```

1 件のランの流れ：

1. API がサーバー上でケースを作る（CadQuery による CAD、MeshNavo によるメッシュ、ソルバーの入力）。
2. SSH でクラスタにコピーし、Slurm / PBS のジョブスクリプトを書いて投入する。
3. スケジューラとソルバーのログを監視し（進捗のライブ表示）、終了後に結果を 1 つのアーカイブで取得する。
4. KPI と 3D 表示を作り、Dashboard に表示する。

クラスタ側に必要なのは SSH での接続だけです。クラスタからサーバーへ接続することはありません。

## 2. 必要なリソース

### Simkivo サーバー

| 項目 | 要件 |
|---|---|
| OS | macOS（Apple シリコンで確認済み）または Linux（x86_64 / arm64） |
| CPU・メモリ | 最低 4 コア・8 GB。大きな 3D 結果（非定常 CFD）を開くなら 16 GB を推奨 |
| ディスク | Python と Node の環境で約 5 GB、加えて結果の保存領域。10 秒の LES 1 件で約 1 GB、定常計算は数 MB |
| ソフトウェア | [uv](https://docs.astral.sh/uv/)（Python 3.12 を自動で用意）、Node.js 20.9 以上、OpenSSL、Git、OpenSSH クライアント |
| Docker | ローカルの開発用クラスタ（6 章）を使う場合のみ |

### ローカルの開発用クラスタ（任意、Docker）

| 項目 | 要件 |
|---|---|
| Docker | Docker Desktop または Docker Engine と Compose |
| Docker に割り当てる CPU・メモリ | `infra/dev-cluster/compose.yaml` に合わせて 12 CPU・8 GB（Slurm 8 CPU・5 GB、PBS 4 CPU・2.5 GB）。小さいマシンでは同ファイルの `cpus` と `mem_limit` を下げる |
| ディスク | イメージ約 4.5 GB とジョブのディレクトリ |

### HPC クラスタ（1 台ごと）

| 項目 | 要件 |
|---|---|
| スケジューラ | ログインノードに Slurm、または OpenPBS / PBS Pro（`sbatch`・`squeue`・`sacct`、または `qsub`・`qstat`・`qdel`）。または Kubernetes 1.33 以上と、`kubectl` の使える投入用ホスト（後述の C） |
| 共有ファイルシステム | ジョブ用ディレクトリ（`workdir_root`）とソルバーのラッパー（`solvers_root`）が、ログインノードと計算ノードの両方から見えること |
| OpenFOAM | v2606（openfoam.com 版）。`/usr/lib/openfoam/openfoam2606` 以外にある場合は `OPENFOAM_ROOT` を設定 |
| MPI | Open MPI 4.1.x。OpenCourant の MPI 版は 4.1.1（Rocky Linux 9）と 4.1.2（Ubuntu 22.04）で確認済み、4.1.6 では異常終了する |
| OpenCourant | `simkivo deploy-solvers --opencourant` で導入する。この場合、ログインノードから github.com への HTTPS 接続が必要（または自分でリリースを配置する） |
| アクセス | 鍵認証で入れる SSH アカウント |

### Azure（任意。Dashboard からクラスタを作る場合）

| 項目 | 要件 |
|---|---|
| Azure CLI | Simkivo サーバーに `az` を入れ、リソースの所有者になるユーザーで `az login` しておく |
| 権限 | サブスクリプションの所有者、または共同作成者とユーザー アクセス管理者（CycleCloud VM のマネージド ID にロールを付与するため） |
| クォータ | プランに出る VM ファミリの vCPU（AMD の `Das_v7` / `Fas_v7` を優先し、足りなければ Intel）と、計算ノード用の Spot vCPU。足りないときはプランに警告が出る |
| ネットワーク | Simkivo サーバーから Azure への HTTPS と、CycleCloud VM のパブリック IP への SSH・HTTPS（作成時に指定したアドレスにだけ開く） |

### LLM ホスト（任意）

| 項目 | 要件 |
|---|---|
| ソフトウェア | [Ollama](https://ollama.com) |
| モデル | 既定の `qwen4-ja:35b-a3b-iq4xs` はダウンロード 32 GB（GGUF 2 ファイル）で、読み込むと GPU メモリまたはユニファイドメモリを約 32 GB 使う。Ollama のライブラリには無いので、下の手順で一度作る。`qwen3.5:35b-a3b-q4_K_M`（`ollama pull`、約 24 GB）は手軽だが CAE の課題に正しく答える割合が低い。ツール呼び出しに対応した Ollama のモデルなら、会話ごとに選べる |
| 配置 | サーバーと同じマシン（いちばん簡単）、または LAN 内の別のマシン |

LLM が無くても、Chat ページ以外はすべて使えます。

**既定のローカルモデル**：`qwen4-ja:35b-a3b-iq4xs` は Qwen4-35B-A3B のコミュニティ版 [mattyatea/Qwen4-35B-A3B-UD-IQ4_XS-JA-NoZhLeak-GGUF](https://huggingface.co/mattyatea/Qwen4-35B-A3B-UD-IQ4_XS-JA-NoZhLeak-GGUF)（Apache 2.0）です。日本語の回答に簡体字やハングルを書けないようにしただけで、ほかは Qwen4 と同じです。[LLM ベンチ](BENCH.ja.md)では日本語 60/72、英語 63/72 試行に合格しました（`qwen3.5:35b-a3b-q4_K_M` は 38 と 35。[結果](https://github.com/hirtanak/simkivo/wiki/Local-LLM-Upgrade-Benchmark)）。Ollama 0.40.21 以降が必要です。LLM ホストで一度だけ取り込みます。

```bash
hf download mattyatea/Qwen4-35B-A3B-UD-IQ4_XS-JA-NoZhLeak-GGUF --include "*-of-00002.gguf" --local-dir ~/models/qwen4-ja
cat > ~/models/qwen4-ja/Modelfile <<'MF'
FROM ./Qwen4-35B-A3B-UD-IQ4_XS-JA-NoZhLeak-00001-of-00002.gguf
RENDERER qwen4
PARSER qwen4
PARAMETER min_p 0.05
MF
cd ~/models/qwen4-ja && ollama create qwen4-ja:35b-a3b-iq4xs -f Modelfile
```

`min_p` は 0.01 以上（または `top_k` を 40 以下）のままにしてください。消した語が回答に出ないのはこの設定のためです。日本語の回答に英単語が混じることはまだあります（約 5 試行に 1 回）。

**オフラインとオンラインの LLM**：`SIMKIVO_LLM_MODE` で、Chat の会話をどこへ送ってよいかを決めます。

| モード | Chat で使えるもの | サイトの外へデータが出るか |
|---|---|---|
| `offline`（既定） | ローカル LLM（Ollama）だけ。クラウドの API のクライアントは読み込まない | 出ない |
| `online` | Claude API（既定は `claude-opus-5-5`）か OpenAI API（既定は `gpt-6.2-sol`） | 出る（Anthropic か OpenAI へ） |
| `hybrid` | 会話を作るときにいずれかを選ぶ | Claude・OpenAI を選んだ会話だけ |

会話は作ったときのプロバイダに固定されます。Claude・OpenAI の会話は `offline` でも読めますが、続けることはできません。クラウドの API を使うには `pip install 'simkivo-api[online]'`（または `simkivo-llm[anthropic]` / `simkivo-llm[openai]`）と API キー（5 章）が必要です。同じ CAE の課題でのモデルの比較は [LLM ベンチ](BENCH.ja.md) を参照してください。ローカルのモデルでは、回答文中の数値の読み違いが Claude より多くなります。ツールが返す表の数値はどちらでも正確です。

## 3. ネットワークとポート

| 接続元 | 接続先 | ポート | 用途 | 公開範囲 |
|---|---|---|---|---|
| クライアント PC | サーバー | TCP 8443（HTTPS） | Dashboard | 許可した接続元のみ（`SIMKIVO_ALLOW`） |
| クライアント PC | サーバー | TCP 8080（HTTP） | HTTPS への転送のみ | 同上。`SIMKIVO_HTTP_PORT=` で無効にできる |
| Dashboard | API | TCP 8000 | API の中継 | **ループバックのみ**（127.0.0.1）。外部に公開しないこと |
| サーバー | クラスタのログインノード | TCP 22（SSH） | ケースの転送、投入、監視、結果の取得 | サーバーからの外向き |
| サーバー | LLM ホスト | TCP 11434（HTTP） | Chat | Ollama には**認証が無い**。ファイアウォールでサーバーのアドレスだけに絞るか、SSH トンネルを使う |
| サーバー | AWS / CycleCloud | TCP 443 | クラウドクラスタの起動・停止・状態取得 | 外向き |
| サーバー | Azure の管理 API、CycleCloud VM | TCP 443、22 | Azure のサーバーとクラスタの作成・管理。クラスタのノードへの SSH は CycleCloud VM を経由する | 外向き。VM の NSG は作成時に指定したアドレスだけを許可 |
| クラスタのノード（Azure） | dl.openfoam.com、Ubuntu のアーカイブ、bootstrap.pypa.io、github.com | TCP 443 / 80 | 初回起動時の OpenFOAM と Open MPI のパッケージ、CycleCloud の Slurm インストーラが使う pip、OpenCourant のダウンロード | クラスタのサブネットから外向き（Azure の既定の外向き通信） |
| ログインノード | github.com | TCP 443 | OpenCourant のダウンロード（1 回のみ） | 外向き、任意 |
| サーバー（ローカル） | 開発用クラスタ | TCP 2221、2222 | Docker クラスタへの SSH | 127.0.0.1 にのみ公開 |

## 4. アドレスとアクセスの設定

環境ごとの値は、リポジトリ直下の `local.env` に書きます。このファイルは `.gitignore` に入っているので、コミットされることはありません。雛形から作ります。

```bash
cp local.env.example local.env
chmod 600 local.env
```

| 変数 | 既定値 | 意味 |
|---|---|---|
| `SIMKIVO_ALLOW` | `127.0.0.1/32,::1/128` | Dashboard に接続できるアドレス範囲（CIDR、カンマ区切り）。LAN を加える場合は例えば `127.0.0.1/32,::1/128,192.168.1.0/24`、または個々のクライアントのアドレス。範囲外からの接続は拒否され、ログに残る |
| `SIMKIVO_OLLAMA_URL` | `http://localhost:11434` | Ollama の URL。例：`http://192.168.1.20:11434` |
| `SIMKIVO_LLM_MODEL` | `qwen4-ja:35b-a3b-iq4xs` | Chat の既定のローカルモデル（GGUF から作る。2 章の LLM ホストを参照）。`ollama pull` だけで済ませるなら `qwen3.5:35b-a3b-q4_K_M` |
| `SIMKIVO_LLM_MAX_TOKENS` | `16000` | ローカルモデルが 1 回の回答で生成できる最大トークン数（Ollama の `num_predict`）。同じ内容を繰り返し続けるモデルを止める |
| `SIMKIVO_LLM_MODE` | `offline` | `offline`、`online`、`hybrid`（2 章の LLM ホストを参照） |
| `SIMKIVO_CLAUDE_MODEL` / `SIMKIVO_CLAUDE_EFFORT` | `claude-opus-5-5` / `medium` | オンラインの会話で使う Claude のモデルと effort（`low`〜`max`） |
| `SIMKIVO_OPENAI_MODEL` / `SIMKIVO_OPENAI_EFFORT` | `gpt-6.2-sol` / `medium` | オンラインの会話で使う OpenAI のモデルと推論の effort |
| `SIMKIVO_OPENAI_COMPAT_URL` / `SIMKIVO_OPENAI_COMPAT_MAX_TOKENS` | `http://localhost:8000/v1` / `8192` | OpenAI 互換の Chat Completions API を持つローカルのサーバー（プロバイダ `openai_compat`。mlx-lm、vLLM、llama-server）と、1 回の回答の最大トークン数。入力と回答の合計がサーバーの文脈長に収まるようにする。`SIMKIVO_OPENAI_COMPAT_KEY` を設定すると bearer トークンとして送る。URL を設定すると、そのサーバーのモデルを Chat で選べる。最初に選ばれるモデルは `SIMKIVO_OPENAI_COMPAT_MODEL`（既定はサーバーの一覧の先頭） |
| `SIMKIVO_STUDY_BUDGET_USD` / `SIMKIVO_STUDY_MAX_RUNS` | `100` / `1000` | スタディの予算の既定値（スタディごとに変更できる） |
| `SIMKIVO_SURROGATE_HOST` | – | ニューラルネットのサロゲートを SSH で学習させるホスト（`user@host`、鍵認証、`BatchMode`）。未設定なら API と同じマシンで学習し、`torch` が必要 |
| `SIMKIVO_SURROGATE_PYTHON` | `python3` | そのホストで Python を動かすコマンド。numpy と PyTorch が必要（例：`~/venv/bin/python`。Pascal 世代の GPU には CUDA 12.6 版）。サイト独自のラッパーを前に置ける（例：学習の間ほかのサービスから GPU を空けるもの。`~/bin/gpu-wrapper ~/venv/bin/python`） |
| `SIMKIVO_FIELD_EPOCHS` / `SIMKIVO_FIELD_TIMEOUT_S` | `200` / `7200` | 表面の場のニューラルなサロゲートのエポック数と、学習の時間の上限（KPI のニューラルなサロゲートと同じホスト・Python・GPU の確認を使う。GPU の空きは 2500 MB 以上が必要） |
| `SIMKIVO_SURROGATE_MIN_GPU_MB` / `SIMKIVO_SURROGATE_GPU_WAIT_S` | `1024` / `0` | 学習を始めるときに必要な GPU の空きメモリと、空くのを待つ秒数。空かなければ `auto` は CPU で学習し（理由を表示）、`cuda` はエラーにする |
| `SIMKIVO_SURROGATE_SSH_KEY` / `SIMKIVO_SURROGATE_DEVICE` / `SIMKIVO_SURROGATE_TIMEOUT_S` | – / `auto` / `900` | SSH の鍵、`auto`・`cpu`・`cuda`、1 回の学習の時間の上限 |
| `SIMKIVO_CLUSTERS` | `examples/clusters.yaml` | クラスタの登録ファイル。実際の設定はリポジトリの外に置く（例：`~/.config/simkivo/clusters.yaml`） |
| `SIMKIVO_HTTPS_PORT` / `SIMKIVO_HTTP_PORT` | `8443` / `8080` | Dashboard のポート（`SIMKIVO_HTTP_PORT=` で転送を無効化） |

**TLS 証明書**：初回起動時に `infra/web/gen-tls.sh` がローカル CA とサーバー証明書を `var/tls/` に作ります。証明書に入る名前は、ホスト名、`<ホスト名>.local`、`localhost`、およびその時点のマシンの IPv4 アドレスすべてです。

- **アドレスが変わったとき**：`infra/web/gen-tls.sh` を再実行して再起動します。CA は変わりません。
- **クライアント側の信頼設定**：各クライアントに `var/tls/ca.crt`（`ca.key` は**絶対に渡さない**）を、信頼するルート証明書として 1 回だけ登録します。
  - **macOS**：`sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain ca.crt`
  - **Windows**：`ca.crt` を開く →「証明書のインストール」→「ローカル コンピューター」→「信頼されたルート証明機関」
  - **iOS / iPadOS**：プロファイルをインストールし、「設定 → 一般 → 情報 → 証明書信頼設定」で有効にする
- **更新**：サーバー証明書の有効期間は 397 日です。`gen-tls.sh` の再実行で更新します。

**Ollama を別のマシンで動かす場合**：Ollama を LAN で待ち受けにし（`OLLAMA_HOST=0.0.0.0:11434`）、そのマシンのファイアウォールで Simkivo サーバーのアドレスだけを許可します。Mac なら、pf を使う補助コマンドが `infra/macstudio-llm-lan` にあります（`llm-lan open | close | status`）。Ollama をループバックのままにして、SSH トンネルを使う方法もあります。

```bash
ssh -fN -L 11435:127.0.0.1:11434 USER@OLLAMA_HOST
# local.env: SIMKIVO_OLLAMA_URL=http://127.0.0.1:11435
```

## 5. 認証と資格情報

| 対象 | 方法 | 保存場所 |
|---|---|---|
| Dashboard のログイン | ユーザー名とパスワード。`uv run simkivo-api user add NAME`（パスワードを 2 回入力）、`user passwd NAME`（そのユーザーの全端末のセッションも無効になる）、`user delete NAME`、`user list`。利用者が自分で登録する機能は無い | `var/simkivo.db`（パスワードは scrypt でハッシュ化） |
| セッション | 署名付き Cookie（HttpOnly、Secure、SameSite=Strict、有効期間 7 日。シングルサインオンでは 12 時間、`SIMKIVO_OIDC_SESSION_HOURS`）。同じ接続元からログインに 5 回失敗すると 10 分間ロック | 署名鍵 `var/secret.key`（権限 600 で自動作成）。削除すると全セッションが無効になる |
| CSRF 対策 | 状態を変えるリクエストには `X-SIMKIVO-CSRF: 1` ヘッダが必須（Dashboard は付けるが、他サイトのページからは付けられない） | – |
| データの分離 | 各ユーザーには自分のラン・会話・イベントだけが見える | – |
| クラスタへの接続 | SSH の鍵認証。`clusters.yaml` の `key_file`、省略時は ssh-agent。踏み台（`jump_host`）も指定可 | 鍵ファイル。`clusters.yaml` にはパスだけを書き、鍵そのものは書かない |
| クラスタのホスト鍵 | `strict_host_key: true`（既定）で `~/.ssh/known_hosts` と照合する。Clusters 画面で接続するときにフィンガープリントを確認するか、事前に一度 `ssh` で接続する。`false` はローカルの Docker クラスタ専用 | `~/.ssh/known_hosts` |
| AWS ParallelCluster | `pcluster` CLI と、AWS の通常の資格情報（`clusters.yaml` の `profile`、環境変数、SSO） | `~/.aws/` |
| Azure（Dashboard から作成） | サーバーの `az login`。CycleCloud サーバーごとに新しい SSH 鍵と管理者パスワードを作り、再利用しない。サーバーの削除とともに消す | `var/cloud/<サーバー>/`（所有者のみ） |
| Azure CycleCloud（既存） | 状態の取得は REST の Basic 認証で、`credentials_env` で指定した環境変数から読む（既定 `CYCLECLOUD_CREDENTIALS=user:password`）。起動・停止は `cyclecloud initialize` 済みの `cyclecloud` CLI | 環境変数または `local.env`（権限 600）、CycleCloud CLI の設定 |
| Ollama | 認証なし（4 章を参照） | – |
| Claude API（online / hybrid モード） | `ANTHROPIC_API_KEY`、または API を動かすユーザーの `ant auth login` のプロファイル | 環境変数または `local.env`（権限 600）。リポジトリには置かない |
| OpenAI API（online / hybrid モード） | `OPENAI_API_KEY` | 環境変数または `local.env`（権限 600）。リポジトリには置かない |
| API トークン（スクリプト、CI、MCP クライアント） | `Authorization: Bearer skv_...`。**API tokens** 画面か `simkivo-api token create 名前` で作る。scope は read / write / admin、既定で 90 日、1 分あたり 120 回。[MCP.ja.md](MCP.ja.md) を参照 | `var/simkivo.db` にトークンの SHA-256 だけ。値は作ったときに一度だけ表示 |

補足：

- **クラスタを使える人。** クラスタは、Clusters 画面の **Access** で制限するまで全員に開いています（ログインした人は誰でもランを投入できます）。制限すると、メンバーと管理者にだけ見えます。メンバーはユーザーかグループ（シングルサインオンのグループ、または `simkivo-api user groups`）で、役割は次のどちらかです。
  - *user*：ランの投入とターミナル。
  - *manager*：それに加えて、起動・停止、ソルバーの配布、設定とメンバーの変更。接続先（ホスト、ログイン、鍵、クラウドのプロバイダ）を変えられるのは管理者だけです。Simkivo のサーバー自身で動くクラスタ（transport が `local`）は、どの設定も管理者だけが変えられます。
  管理者はすべてのクラスタで何でもでき、クラスタの追加・削除と、クラウドのサーバーの作成・起動・停止・削除は管理者だけができます。設定はクラスタの名前で保存するので、`clusters.yaml` のクラスタにも効きます。権限を外しても、すでに投入したランは動き続け、その人の結果も読めます。
- Chat からジョブを投入・キャンセルする操作は、必ず止まってユーザーの承認を待ちます。MCP クライアントからの要求も同じです。
- ログ、監査ログ、ヘルスチェック、バックアップ、`simkivo-api doctor` は [OPERATIONS.ja.md](OPERATIONS.ja.md) を参照してください。
- `var/`、`local.env`、鍵、実際の `clusters.yaml` はコミットしないこと。前の 3 つはリポジトリの `.gitignore` で除外済みです。

**シングルサインオン（OIDC、任意）。** ID 基盤（Microsoft Entra ID、Keycloak、Google など）に Simkivo を Web アプリとして登録します。リダイレクト URL は `https://<サーバー>:8443/api/auth/oidc/callback` です。`local.env` に `SIMKIVO_OIDC_ISSUER`、`SIMKIVO_OIDC_CLIENT_ID`、`SIMKIVO_OIDC_CLIENT_SECRET`、`SIMKIVO_OIDC_REDIRECT_URL` を設定すると（`local.env.example` 参照）、ログイン画面に **Sign in with …** が出ます。Simkivo サーバーから ID 基盤への外向き HTTPS と、ブラウザから ID 基盤への接続が必要です。
- ログインできる人：`SIMKIVO_OIDC_ALLOWED_ROLES`（`roles` クレーム。Entra ID ではこれを推奨）、`SIMKIVO_OIDC_ALLOWED_GROUPS`、`SIMKIVO_OIDC_ALLOWED_DOMAINS`（メールのドメイン）。設定したものはすべて満たす必要があります。
- 管理者：`SIMKIVO_OIDC_ADMIN_ROLES` か `SIMKIVO_OIDC_ADMIN_GROUPS` に入っている間だけ管理者になります（ログインのたびに確認）。Users 画面や `simkivo-api user role 名前 admin` で付けた管理者は、そのまま残ります。
- 退職や異動のとき：SSO のログインは 12 時間で切れるので（`SIMKIVO_OIDC_SESSION_HOURS`）、ID 基盤で止めた人はそれまでに使えなくなります。API トークンは、最後のログインから 30 日で止まり（`SIMKIVO_OIDC_TOKEN_IDLE_DAYS`）、次のログインで再び使えます。すぐにすべて止めるには、Users 画面の **Disable**（または `simkivo-api user disable 名前`）を使います。ログイン、API トークン、ターミナル、Simkivo がクラスタに作ったアカウントが止まり、本人がそこで投入したジョブは取り消されます。Simkivo のランは続き、データも残ります。
- 初回のログインでユーザーを作ります（名前はメールから）。既存のローカルユーザーのランを引き継ぐには、先に `simkivo-api user email 名前 メールアドレス` を実行します。そのメール（確認済み）のアカウントがそのユーザーに紐づきます。
- `SIMKIVO_AUTH=both`（OIDC 設定時の既定）はローカルのパスワードも使えます（管理者の非常用など）。`oidc` にするとパスワードは使えません。
- `simkivo-api doctor` は、設定と、ID 基盤が応答するかを確認します。失敗したログインは、Entra ID のエラー番号（`AADSTS...`）とともに監査ログに残ります。

**Microsoft Entra ID の手順**（Entra 管理センターで、テナントの管理者が行います）：

1. **アプリの登録 → 新規登録**：この組織ディレクトリのみに含まれるアカウント。リダイレクト URI は種類 **Web** で `https://<サーバー>:8443/api/auth/oidc/callback`。利用者が Simkivo を開くときの名前を使い、`SIMKIVO_OIDC_REDIRECT_URL` と完全に一致させます。
2. **アプリ ロール**：`Simkivo.User` と `Simkivo.Admin` を作ります（この文字列は*値*に入れます）。許可されるメンバーの種類は **ユーザーまたはグループ**。
3. **トークン構成 → オプションの要求を追加 → ID**：`email`。スタディをグループで共有するなら、**グループ要求の追加 → アプリケーションに割り当てられているグループ** も設定します。
4. **証明書とシークレット**：クライアント シークレットを作り、その*値*を `SIMKIVO_OIDC_CLIENT_SECRET` に入れます。期限が来るとログインできなくなるので、期限を控えておきます。
5. **API のアクセス許可**：Microsoft Graph の委任された `openid`、`email`、`profile`。**管理者の同意を与えます**。
6. **エンタープライズ アプリケーション → このアプリ → プロパティ**：**割り当てが必要ですか** を「はい」にします。**ユーザーとグループ** で、使う人をどちらかのロールに割り当てます。グループをロールに割り当てるには Entra ID P1 か P2 が必要です。
7. `local.env` に次を設定し、API を再起動します。

```bash
SIMKIVO_OIDC_ISSUER=https://login.microsoftonline.com/<テナント ID>/v2.0
SIMKIVO_OIDC_CLIENT_ID=<アプリケーション (クライアント) ID>
SIMKIVO_OIDC_CLIENT_SECRET=<シークレットの値>
SIMKIVO_OIDC_REDIRECT_URL=https://<サーバー>:8443/api/auth/oidc/callback
SIMKIVO_OIDC_NAME=Microsoft
SIMKIVO_OIDC_ALLOWED_ROLES=Simkivo.User
SIMKIVO_OIDC_ADMIN_ROLES=Simkivo.Admin
```

Simkivo は社内ネットワークの中だけで構いません。Entra ID から Simkivo へは接続せず、ブラウザが戻されるだけです。`SIMKIVO_OIDC_ALLOWED_ROLES` は必ず設定し、**割り当てが必要ですか** だけに頼らないでください。確認したときは、割り当てを外した直後のアカウントが Entra ID を通り、この設定だけで止まりました。Entra ID ではメールのドメインで制限しないでください。`email` はないことも、変わることもあります。

## 6. ゼロからのインストール

### 6.1 サーバー

```bash
git clone https://github.com/<owner>/simkivo.git
cd simkivo
uv sync                                    # Python 3.12 環境と全パッケージ
uv run pytest                              # 任意：ユニットテスト
(cd apps/dashboard && npm ci && npm run build)
cp local.env.example local.env && chmod 600 local.env   # 編集する（4 章）
uv run simkivo-api user add USERNAME      # 最初のログインを作成
```

`uv sync` は、クラッシュボックスのメッシャー [MeshNavo](https://github.com/hirtanak/MeshNavo) も導入します。wheel があるのは macOS arm64 と Linux arm64（glibc 2.28 以上）だけです。x86_64 を含むほかの環境ではソースからビルドするため、Rust（1.100.1 で確認）と C のリンカーが必要です。使える形状と Gmsh のメッシュとの違いは [simkivo-model](../packages/simkivo-model/README.ja.md#クラッシュボックスのメッシャー-meshnavo) を参照してください。

**Gmsh は導入しません。** Gmsh は GPL で、バージョン 5 は AGPL のソフトウェアです（[外した理由](compliance/licensing-0.9.0.md#gmsh-is-left-out)、英語）。必要になるのは、製品 `bench_cylinder` と、`mesher: gmsh` のクラッシュボックスだけです。0.9.0 より前のクラッシュボックスのランはすべて Gmsh なので、同じ条件でトライアルを追加する場合にも必要です。自分で使う場合は、次のように追加します。

```bash
uv sync --group gmsh                       # あとで --group なしの `uv sync` を実行すると外れる
```

Simkivo 0.8.0 の Gmsh は 4.15.2 でした。このグループで入る 5.0.0 は、ビード付きの管で違うメッシュを作ります（[比較](validation/0.9.0-release-qualification.md#gmsh-4152-and-500)、英語）。以前のランを厳密に再現するには、`v0.8.0` のチェックアウトを使ってください。

**リリースの wheel から導入する場合**（API、CLI、ライブラリ。Dashboard は含まれない）：

```bash
uv venv --python 3.12 simkivo && cd simkivo          # リリースの *.whl を ../dist に置いておく
uv pip install --python bin/python "simkivo-model[meshnavo] @ file://$(ls "$PWD"/../dist/simkivo_model-*.whl)" \
  $(ls ../dist/*.whl | grep -v simkivo_model-)
```

追加指定 `meshnavo` を付けない場合は、クラッシュボックス以外が使えます。クラッシュボックスは、何が足りないかを示して止まります。ネットワークや Rust のない機械には、同じプラットフォームと Python の機械で MeshNavo の wheel を 1 回作り（`pip wheel meshnavo`）、ほかの wheel と一緒に導入します。

**wheel で導入した環境を更新する場合**（リリースごとに `scripts/check_upgrade.sh` が、0.8.0 からの更新と復元を同じ手順で確認しています）：

```bash
bin/simkivo-api backup --dir ../backup                # API を止めてから。以前の *.whl も残しておく
uv pip install --python bin/python "simkivo-model[meshnavo] @ file://$(ls "$PWD"/../dist/simkivo_model-*.whl)" \
  $(ls ../dist/*.whl | grep -v simkivo_model-)
uv pip uninstall --python bin/python gmsh             # 0.8.0 が導入したもの。更新だけでは消えない
bin/simkivo-api db upgrade && bin/simkivo-api kpis backfill
```

`kpis backfill` は、以前のクラッシュボックスのピーク荷重が信頼できるかどうかの確認項目を追加します。実行するまで、それらのランはピーク荷重では順位が付きません。

元に戻すには、以前の wheel を導入し、`simkivo.db` をバックアップに置き換えます。以前の版は、新しいデータベースを読めません。

確認済みの環境は、Linux x86_64（全テスト）と macOS arm64（日常の利用）です。ほかの環境と、ネットワークのない環境への導入は試していません。

0.8.0 のラン、スタディ、モデルは引き続き見られます。どの版の Gmsh で作ったかの記録がないため「版不明の Gmsh」として扱います。新しいランと一緒に順位を付けることはなく、それらで学習したモデルから新しい設計を提案、検証することもできません。スタディを続けるには、新しい DOE から始めてください。

導入していないメッシャーが必要なケースは、ランを作る前に断ります。メッシュが違えば結果も変わるため、別のメッシャーに自動で切り替えることはありません。`scripts/services.sh` は導入済みのものを起動するだけで、何も導入しません。**チェックアウトを更新（`git pull`）したら、毎回 `uv sync`（Gmsh を追加した場合は `--group gmsh` 付き）を実行し、Dashboard をビルドしてから `scripts/services.sh restart` を実行します。**

### 6.2 計算に使うクラスタ

**A：ローカルの Docker クラスタ（開発・お試し用）**

```bash
infra/dev-cluster/setup-keys.sh            # ~/.ssh/simkivo_dev と authorized_keys を作成
# コンテナ用の OpenCourant のリリースを配置（solvers/README.ja.md の「取得と実行」を参照）
docker compose -f infra/dev-cluster/compose.yaml up -d --build
uv run simkivo --config examples/clusters.yaml check dev-slurm
```

**B：既存の Slurm / PBS クラスタを Dashboard から接続する（管理者）**

1. Simkivo サーバーの公開鍵を、ログインノードの自分のユーザーの `~/.ssh/authorized_keys` に登録します。パスフレーズ付きの鍵は ssh-agent 経由でだけ使えます。
2. Clusters 画面の **Connect cluster** で、ログインノード、ユーザー、鍵ファイルを入力し、**Test connection** を押します。初回は、表示されたフィンガープリントをクラスタ管理者から受け取った値と見比べてから信頼します。信頼した鍵は `~/.ssh/known_hosts` に追加されます。登録済みの鍵と異なる鍵は、この画面では受け入れられません。
3. スケジューラ（Slurm、OpenPBS、PBS Professional。Torque は非対応）、キュー、ノードの大きさ、制限時間、MPI のモジュール、OpenFOAM の場所が検出され、フォームに入力されます。ジョブとソルバーのディレクトリは、計算ノードと共有しているファイルシステムを指定します。課金先、スケジューラのオプション（`--qos=long`、`-l place=scatter:excl`）、シェルの行、環境変数は **More settings** で設定します。
4. クラスタのカードで **Deploy solvers**、続けて **Test job** を実行します。Test job は最長 5 分のジョブで、共有ディレクトリ、MPI（許可されていれば 2 ノード）、OpenFOAM、OpenCourant を計算ノードで確かめます。ログインノードに MPI や OpenFOAM がないと **Run check** は警告を出しますが、使えるかどうかは Test job の結果で判断します。
5. 長い計算の前に、小さなランを 1 件流します。設定は、実行中や待機中のランがないときに **Edit** で変更できます。

コマンドでは `simkivo discover USER@HOST --key-file FILE` と `simkivo test-job CLUSTER` を使います。

**C：既存の Kubernetes クラスタを接続する（管理者）**

Simkivo は、ログインノードと同じように「投入用ホスト」に SSH で入り、そこで `kubectl` を実行します。1 件のランが、Kubernetes の Job 1 つになり、ノードごとに Pod が 1 つ動きます。クラスタの中に Simkivo のプログラムは常駐しません。計算ノードが 1 台も動いていないときも、以前のランの結果を読めます。

1. 計算ノード以外のホストを投入用ホストに決めます。`kubectl` が必要で、共有ファイルシステムをマウントしている必要があります。そのファイルシステムを ReadWriteMany の PersistentVolumeClaim にします。ジョブは、投入用ホストと同じパスにマウントします。
2. アカウントを作ります。`kubectl apply -f infra/k8s/simkivo.yaml` で、namespace `simkivo` とサービスアカウントができます。このアカウントにできるのは、その中での Job の作成・開始・参照・削除、Pod の参照・削除、PVC の参照と、任意でノードの参照だけです。同じ namespace に PVC を作り、このアカウントのトークンを入れた kubeconfig を投入用ホストに置きます（モード 600）。クラスタ管理者の kubeconfig は使わないでください。
3. `infra/k8s/solver-image` から、ノードの CPU に合わせてジョブのイメージ（Ubuntu 22.04、OpenFOAM v2606、Open MPI 4.1.2）を作り、ノードから取得できるレジストリに置きます。Simkivo はイメージを公開していません。
4. Clusters 画面の **Connect cluster** で投入用ホストを入力し、**Test connection** を押します。ホストに Slurm や PBS もある場合は、そちらが先に読み込まれるので、**Use Kubernetes** を押します。そのホスト上の kubeconfig のパスを入力して **Read again** を押すと、コンテキスト、namespace、PVC、ノードの大きさ、足りない権限が読み込まれます。イメージと、共有ボリュームのディレクトリを入力します。
5. **Deploy solvers**（ラッパーと OpenCourant を共有ボリュームに置く）、続けて **Test job** を実行します。

補足：

- **複数ノードの MPI**（0.7.4 から）：ランク数が **MPI ranks per node** を超えるランは、**Nodes per job, at most** を上限に複数のノードを使います。ノードごとに Pod が 1 つ動き、先頭の Pod が、ジョブのディレクトリのファイルを通してほかの Pod のランクを起動します。イメージの sshd も MPI Operator も要りません。イメージには Open MPI 4.1 が必要です。
  - 0.7.3 で接続したクラスタでは、`infra/k8s/simkivo.yaml` をもう一度適用します（Job を変更する権限と、同じ namespace の Pod だけがジョブに接続できる NetworkPolicy が加わります）。その後、**Edit** で **Nodes per job, at most** を増やし、**Test job** を実行します。
  - Kubernetes は Pod を 1 つずつ配置するので、複数ノードのラン 2 件が、互いに必要なノードを 1 台ずつ確保したまま止まることがあります。これを防ぐため、Simkivo は 1 件ずつ開始し、前のランのノードがすべてそろってから次を開始します。Simkivo が止まっている間は、新しく開始されません。同じ namespace でほかのプログラムが作る複数ノードの Job は、この順番に入りません。
  - 制限時間は、すべてのノードがそろった時点から数えます。最初の Pod が動いてから 1 時間以内にそろわないランは、その理由を表示して終了します。
  - 小さい計算は、複数ノードにすると遅くなります。8 コアのノード 2 台（2.5 Gbit/s の Ethernet）で、クラッシュボックスは 1 ノードで 10 秒、2 ノードで 81 秒でした。240 万セルの motorBike の 40 反復は、1 ノードで 79 秒、2 ノードで 43 秒でした。
- **CPUs reserved per rank**：Kubernetes はハードウェアスレッドを数えます。x86-64 では 1.9 を入力欄に入れます。1 ランクがほぼ 1 コアを使え、8 コア 16 スレッドのノードに、ノード自身の Pod と 8 ランクが一緒に収まります。
- Pod は、ジョブのディレクトリの所有者として動きます。root では動かず、特権も Kubernetes の API へのアクセスもありません。
- 待機中のランには、スケジューラが示す理由（空きノードがない、イメージを取得できない）が表示されます。どのノードにも入らない大きさのランは取り消されます。
- 制限時間は、ノードが Pod を受け取った時点から数えます。初回のイメージの取得時間も含みます。
- `insecure-skip-tls-verify` を使う kubeconfig は拒否されます。

**B2：既存のクラスタを `clusters.yaml` に書く（既存の Azure CycleCloud、AWS ParallelCluster もこちら）**

1. `examples/clusters.yaml` のコメント内の例を、自分の登録ファイルにコピーし、`SIMKIVO_CLUSTERS` でそのファイルを指定します。設定する項目は次のとおりです。
   - ホスト、ユーザー、鍵
   - `workdir_root`、`solvers_root`
   - `modules`、`env`（`OPENFOAM_ROOT`、`SIMKIVO_MPIRUN_FLAGS: ""`）
   - キュー、制限時間
   - クラウドの場合は `parallelcluster:` または `cyclecloud:` の欄と、必要なら `price_per_core_hour`
2. 一度 `ssh` で接続して、ホスト鍵を `~/.ssh/known_hosts` に登録します。
3. ソルバーのラッパーをコピーします。クラッシュ解析を使う場合は OpenCourant も導入します（クラスタのカードの **Deploy solvers** でも同じことができます）。

   ```bash
   uv run simkivo deploy-solvers CLUSTER --opencourant
   ```

4. クラスタを診断します。

   ```bash
   uv run simkivo check CLUSTER
   ```

   `[FAIL]` の行がないことを確認します。同じ診断は Dashboard の Clusters ページからも実行できます。続けて `uv run simkivo test-job CLUSTER` で計算ノードを確かめます。
5. 長い計算の前に、Dashboard から小さなランを 1 件流します（例：既定パラメータのクラッシュボックス）。

**C：Dashboard から Azure CycleCloud のクラスタを作る**

1. Simkivo サーバーに Azure CLI を入れ、`az login` します。
2. Clusters 画面の **Azure CycleCloud** の枠で **New server** を選び、サブスクリプション、名前、リージョンを指定します。Simkivo は読み取りだけのチェック（ログイン、権限、クォータ、名前の重複）をしてから料金付きのプランを表示します。承認するまで何も作りません。**Slurm** や **OpenPBS** にチェックを入れると、サーバーの準備ができしだいそのクラスタも作ります（料金もプランに合わせて表示します）。
3. サーバーは専用のリソースグループ `simkivo-<名前>-rg` に作られ、すべてのリソースに `managed-by=simkivo` と `simkivo-server=<名前>` のタグが付くので、Azure ポータルで見つけやすくなっています。CycleCloud 8.11 を Ubuntu の VM（OS ディスク 128 GB）に入れます（約 5 分）。
4. 後からクラスタを足すには、同じ枠の **Slurm cluster** / **OpenPBS cluster**（またはサーバーの行の **Add cluster**）で、Slurm か OpenPBS、ノードの OS（既定は Ubuntu 22.04。InfiniBand のサイズには Azure HPC イメージ。OpenPBS は AlmaLinux / Rocky）、サイズ（`auto` は AMD の v7 を優先）、計算ノードの最大数、Spot（既定）、アイドル停止を選びます。計算ノードはジョブがある間だけ起動します。通常の Ubuntu のノードは初回起動時に OpenFOAM v2606 と Open MPI 4.1.2 を入れ（HPC イメージは独自の MPI を使い、OpenFOAM は入れない）、MPI のジョブは計算用サブネットで複数ノードにまたがります。クラスタが起動するとソルバーのラッパーと OpenCourant を配置します。
5. 任意：サーバーの **Build node image** で、OpenFOAM と Open MPI を入れた Ubuntu 22.04 のイメージを作ります（同じリソースグループの Azure Compute Gallery、初回に約 30 分）。その後に作るクラスタのノードはこのイメージで起動し、数分早く使えるようになります。
6. しばらく使わないクラスタは **Stop** します。ノードは消えますが、スケジューラのディスク（`/sched`、`/shared`：ホームとジョブのディレクトリ）は残り、**Start** で付け直されます（約 5〜7 分）。**Delete** は CycleCloud でクラスタを削除してからディスクも削除します（CycleCloud は永続ディスクを消さないため、そのクラスタのタグが付いたディスクを Azure から削除し、その旨を表示します）。サーバーを使わないときはサーバーを停止します（先にそのクラスタを停止します）。サーバーを削除するとリソースグループごと削除します。

クラスタのカードの **Deploy solvers** は、ソルバーのラッパーを配置し直し（Simkivo の更新後や、手で追加したクラスタに）、OpenCourant を導入します。

**ブラウザのターミナル（任意）。** `local.env` で `SIMKIVO_TERMINAL=on` とし、`SIMKIVO_TERMINAL_USERS` に自分のログイン名を入れると、Azure CycleCloud のクラスタのカードとそのランに **Terminal** ボタンが出ます（実行中のランには **Terminal on compute node** も出ます）。ボタンを押すとブラウザの別タブでシェルが開きます。開く場所はスケジューラノード（ランから開いた場合はそのジョブのディレクトリ）で、CycleCloud VM 経由の SSH で接続します。ネットワークに新しく開く口はありません。
- ターミナルは、クラスタの管理ユーザー（`sudo` 可。クラスタ側では、誰の操作か区別できません）か、本人のアカウント（次の段落）で開きます。新しく作るクラスタは本人のアカウントが既定です。以前のバージョンで作ったクラスタは、管理者が切り替えるまで管理ユーザーのままです。
- すべてのセッションを記録します（誰が・どこに・いつ・どう終わったか）。入出力も `SIMKIVO_TERMINAL_RECORD_DAYS`（30）日間 `var/terminal/` に保存します。自分の記録は Clusters 画面の **Terminal sessions** からダウンロードできます（asciicast 形式。`asciinema play` で再生）。
- 入力が 30 分ない場合、または合計 8 時間で切断します。開いている間、そのクラスタはアイドル停止しません。クラスタを使う権限がなくなったときも、15 秒以内に切断します。

**本人のアカウントで開くターミナル（任意）。** 管理者がクラスタごとに選びます。カードの **Terminal account** で **Terminals open as each person's own account** を選びます。

Simkivo が Azure に作ったクラスタでは、各自が **Set up my account** を 1 回押します。Simkivo が、そのクラスタのノードに `sudo` のないアカウントを作ります（CycleCloud のノードユーザー機能。ホームは `/shared/home`）。名前はログイン名から決まります。1〜2 分かかり、クラスタが起動している必要があります。
- クラスタを使う権限がなくなったとき、利用者が削除されたとき、本人が **Remove** を押したとき、クラスタを共有アカウントに戻したときは、そのクラスタのノードでアカウントを閉じます。開いているセッションとバックグラウンドのプロセスを終了し、crontab を削除し、本人が自分で投入したジョブを取り消します。通常は 3 分以内です。ファイルは残ります。Simkivo から投入したランは共有アカウントのものなので、動き続けます。CycleCloud VM が停止しているときは、起動するまで繰り返し試します。
- アカウントを閉じるとシェルは使えなくなりますが、ホームにある SSH の鍵は残ります。自分の鍵を追加していて、ノードのプライベートアドレスに届く人は、ポート転送だけは続けられます。ノードにパブリックアドレスはありません。
- ターミナル機能全体を無効にしても（`SIMKIVO_TERMINAL`）、アカウントは閉じません。
- **Terminal on compute node** は、本人としてそのノードに直接つなぎます。
- このクラスタの Slurm には既定のパーティションがありません。`sbatch -p htc job.sh` のように指定してください（`sinfo` で一覧が出ます）。

自分で接続したクラスタ（Slurm、PBS、Kubernetes の投入用ホスト）では、サイトのアカウントを使います。
1. Simkivo はアカウントを作りません。各自が **Terminal account** に自分のログイン名を入れ、表示された行をクラスタ側のそのアカウントの `~/.ssh/authorized_keys` に追加します。鍵は Simkivo が 1 人に 1 組作り、秘密鍵は `var/terminal/keys/` に置きます。
2. **Test connection** で実際にログインし、入力した名前のアカウントかどうかを確かめます。成功すると、ターミナルを開けるようになります。
- **Terminal on compute node** は、ログインノードから本人として `ssh` します。サイトの規則に従うので、そのノードで自分のジョブが動いている人しか入れないサイトもあります。

どちらにも共通：
- ランの投入は、これまでどおり共有アカウントで行います。ランからターミナルを開くと、そのランの所有者に、ディレクトリの読み取りを ACL で許可します（ログインノードの `setfacl` と、対応するファイルシステムが必要）。できないときはホームディレクトリで開き、理由を表示します。ファイルを変えたいときはコピーしてください。
- **仕様**（将来のバージョンで変更する可能性があります）：そのために、共有アカウントのホームと、ランまでの途中にあるそのアカウントのディレクトリに、その人の通過の権限（`--x`）を付けます。名前の一覧は見えませんが、全員が読める権限のファイルは、パスを知っていれば開けます。この権限は、ターミナルを閉じても残ります。共有アカウントのホームにある見せたくないファイルは、そのアカウントだけが読める権限（`chmod 600`）にしてください。
- クラウドのクラスタをアイドルで停止する前に、スケジューラのキューを確認します。ターミナルから投入したジョブがあれば停止しません（保留中のジョブは数えません）。
- 管理者には、共有アカウントで開く **Administrator shell** も出ます。使うたびに監査ログに残ります。

### 6.3 起動

```bash
scripts/services.sh start        # 初回は TLS 証明書を作成してから、API と Dashboard を起動
scripts/services.sh status | stop | restart
```

CA を登録した（4 章）許可済みのクライアントから `https://<server>:8443` を開きます。

ログは `var/api.log` と `var/dashboard.log` にあります。拒否した接続元も記録されます。

## 7. 公開前の確認

- [ ] 他のマシンから届くのは Dashboard のポート（8443、必要なら 8080）だけで、API は 127.0.0.1 のまま
- [ ] `SIMKIVO_ALLOW` はできるだけ狭くしてある
- [ ] Ollama にはサーバー以外から接続できない
- [ ] ユーザーごとに個別のログインと強いパスワードがある
- [ ] クラスタ用の鍵は Simkivo 専用で、実クラスタでは ssh-agent またはパスフレーズで保護している
- [ ] 実クラスタはすべて `strict_host_key: true`
- [ ] `var/`、`local.env`、実際の `clusters.yaml` はバックアップし、他人と共有しない

次は [SAMPLES.ja.md](SAMPLES.ja.md) のサンプルケースを実行してみてください。

Simkivo は信頼できる社内ネットワークでの利用を前提にしています。Dashboard をインターネットに直接公開せず、VPN の内側に置いてください。
