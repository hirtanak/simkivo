# AutoSim 向けの時刻歴のエクスポート

[AutoSim](https://github.com/SakanaAI/AutoSim)（Sakana AI、Apache-2.0）は、時刻歴からコーディングエージェントにシミュレータを短い Python のプログラムとして書かせる。Simkivo は AutoSim もエージェントも実行しない。study の時刻歴を AutoSim の問題として書き出し、AutoSim に渡すのと同じ採点関数で予測を採点する。対象の製品は今のところ `crashbox`（設計の数値で決まる決定論的な過渡応答）。

## エクスポート

```bash
uv run simkivo-api autosim export --study STUDY_ID --out bundle/        # または --out bundle.zip
```

ログインした状態なら `GET /api/studies/{id}/export/autosim` でも取り出せる（zip。study の読み取り権限が要る）。CLI と同じく監査に `study.export` として記録される。

出力：

| ファイル | 中身 |
|---|---|
| `trajectories.npz` | 共通の時間格子に揃えたフィールド（`crashbox`：0.05 ms × 400 フレームの変位・速度・反力・内部エネルギー）、設計の数値、`split_label`、`design_group`、`design_subgroup`、`design_id`、`run_id` |
| `draft.json` | AutoSim の問題：フィールドと単位、スカラー、dt、窓（最初の 1 フレームを入力、残りを予測）、`split_label` による分割、指標、採用基準を書いた目標 |
| `simkivo_metrics.py` | Simkivo の採点（`scoring.py` をそのまま）を AutoSim のカスタム指標と目的関数として使う |
| `simkivo_meta.json` | manifest：使ったランと除外したラン（理由つき）、重複、分割、格子、条件、補間の検査、データと採点のハッシュ |

入るもの：

- **指定した study の完了ランだけ**（`--study` をくり返して複数指定できる）。study に属さないランは `--include-unassigned --product crashbox` を指定したときだけ入る。
- **荷重条件は 1 つ**。options（インパクタの質量・速度、要素サイズなど）が違うランが混ざると断る。`--allow-mixed` を指定すると、違う数値をスカラーとして入れる。
- **補間前の検査**：すべてのフィールドが名前どおりにあること（名前が単位を含む。例：`force_kN`）、有限値、時刻の単調増加、格子の全区間を覆うこと。通らないランは除外し、理由を manifest に書く。端の値で埋めることはしない。
- **時刻歴の出所**：既定はソルバーが出した間引き前の出力（`CRASHBOXT01.csv`）。`--source series` はダッシュボードが描く間引き済みの `series.json` を読む。
- **補間の検査**：格子上のピーク反力と最大つぶれ量を、ソルバーの KPI と比べる。差が 1 % を超えると警告する（格子の間で短いピークが落ちると、どのモデルの誤差も変わるため）。
- **同じ設計のラン**は同じグループにまとめ、分割の同じ側に置く。KPI のばらつきは manifest に書く。`--dedup oldest` を指定すると、最も古いランだけを残す。
- **設計の数値**：`crashbox` は断面と、面（x・y）ごとのビードの本数、衝突端から順に 2 本までのビード（高さ・深さ・幅。無いときは 0）。両方の面にあるビード（`xy`）はそれぞれの面に数える。1 つの面に 3 本以上ある設計は除外する。
- **分割**：設計の群（`crashbox`：ビードなし・1 本・2 本）で層別し、設計単位で 60 / 20 / 20（`--seed`）。`--split file:split.json`（`{run_id: "train" | "val" | "test"}`）で与えることもできる。

## 採点

```bash
uv run simkivo-api autosim score --bundle bundle/ --pred mymodel=pred.npy --baseline gp
```

- 採点するフレーム：予測区間だけ（入力のフレームは除く）。
- 設計ごと：ピーク反力・最大つぶれ量・最後の内部エネルギーの相対誤差と、反力の RMSE。
- 設計の集まり（全体と群ごと）：それぞれの平均と、つぶれ量の最悪値。ピークとつぶれ量の平均誤差が 5 % 以下、つぶれ量の最悪が 15 % 以下、エネルギーの平均誤差が 1 % 以下（整合性の検査）なら合格。合格したモデルの間では反力の RMSE が小さい方を選ぶ。`simkivo_metrics.py` の AutoSim の目的関数も同じ規則にしてある。
- 3 件未満の群は判定せず、`insufficient`（評価不足）と表示する。
- `--pred NAME=PATH`：bundle の順に並べた予測 `[設計, フレーム, フィールド]`。`--baseline gp`：train で学習した KPI の GP と、反力の時刻歴の POD（8 モード）+ GP（入力は学習データの範囲で 0〜1 に揃える）。`--groups subgroup` はビードの面で群を細かく分ける。`--split val|test|val+test|all`、`--json`。

## プログラム

AutoSim のシミュレータ（`fit(train)` と `rollout(initial_window, scalars, dt, n_steps)`）を study に取り込み、モデルとして使える。コードは管理者の承認の後に、別の worker プロセスの中でだけ実行される。

1. **取り込み**（study の編集者）：`POST /api/studies/{id}/programs` に `name`、`code` と、エクスポートと同じ指定の学習データ（`studies`、`history`、`dedup`、`split_labels` = `{ラン ID: train|val|test}`、`scalars` = プログラムが読む順のスカラー名）を渡す。コードは保存して静的に検査するだけで、実行しない。import は `numpy`・`scipy`・`math` だけ（ファイルを読み書きする `scipy.io` などは不可）。`open`・`exec`・`eval`、ダンダー名、`np.save` などのファイル操作の属性は使えない。`getattr` は公開の属性名を文字列で直接書いたときだけ使える。通らないプログラムは `rejected` として残る。
2. **承認**（管理者がコードを読んだ後）：`POST .../programs/{pid}/approve` に `acceptance_studies`（学習データにない計算済みのラン）を渡す。worker が train の行で `fit` を 1 回だけ呼び、モジュールの数値の変数（数、numpy 配列、それらの dict / list）を状態として保存する。それ以外の状態が要るプログラムは失敗する。新しいプロセスで状態を戻し（`fit` は呼ばない）、val / test の行と受入評価のランを、ソルバーの初期フレーム、製品の初期フレーム、もう 1 回の 3 通りで予測する。群ごとの採点と、同じ train で学習した GP / POD+GP の採点が `validation` に入る。
3. **有効化**（管理者）：`POST .../programs/{pid}/enable`（`groups` で絞れる）。受入評価のランで基準を満たし、3 件以上ある群だけを有効にできる。細区分（crashbox のビードの面。例：`1 bead xy`）も 3 件以上あれば判定する。不合格の細区分は群から外し、残りの設計で群を判定し直す。その細区分は適用範囲外のまま残る。3 件未満の細区分と、受入評価のランにない細区分は、群の判定に従う。2 回の予測が一致しないとき、製品の初期フレームで KPI が 0.5 % を超えて変わるとき（crashbox の t = 0 の基部反力は荷重条件から決まらないので 0 にする）は断る。コード・状態・入力の仕様・実行環境（Python、numpy、scipy）・学習データの版・この適用範囲をまとめたハッシュが承認に記録される。
4. **予測**（study の閲覧者）：`POST .../programs/{pid}/predict` に `designs`（パラメータ）を渡す。承認のハッシュに入るものが変わっていれば断る。設計ごとに、プログラムの時刻歴と KPI、GP / POD+GP の KPI（標準偏差つき）と反力が、それぞれのその群での誤差と一緒に返る。有効でない群・細区分の設計や学習データの範囲外の設計には、理由つきで `out_of_scope` が付く。設計ごとに警告の指標 `indicators` も 3 つ返る：`disagreement`（ピーク反力と最大つぶれ量で、プログラムと GP の相対差の大きいほう）、`gp_sd`（GP の標準偏差を予測値で割った値）、`novelty`（最も近い学習設計までの距離を、学習設計どうしの典型的な間隔で割った値）。
5. **提案**（study の閲覧者）：`POST .../programs/{pid}/propose` に `n`（8）、`pool`（20000）、`seed`、`by`（`disagreement`・`gp_sd`・`novelty`）、`random_fraction`（0.2）を渡す。製品が学習データに似た無作為の設計を `pool` 件作り（crashbox：幅と板厚は学習範囲で一様、奥行と長さは学習データで最も多い値、ビードは 0〜2 本）、worker が KPI だけを計算する。指標の大きい設計と、無作為に選んだ設計が返る。どの群の設計も、範囲外の設計も含む。何も投入しない。無作為の分は、指標が偶然より多く大きな誤差を見つけるかを後で確かめるために使う。crashbox では、`disagreement` は主に GP が外れる設計を見つけ、プログラム自身の誤差には `gp_sd` のほうがよく対応した。2 万件は Mac mini の 4 プロセスで約 3 分（worker 1 つのメモリは 100 MB 未満）。
6. **組み合わせ**（管理者、設計メモ 20）：1 つの study で、群ごとに別のプログラムを有効にできる。例えば、ビードありの群は専用に書いたプログラムが、ビードなしは別のプログラムが受け持つ。1 つの群・細区分を受け持つプログラムは 1 つだけで、ほかの有効なプログラムが受け持つ群を有効にしようとすると断る（`groups` で絞る。`[]` はなし）。`subgroups` を渡すと、そのプログラムが有効でない群の、合格した細区分だけを有効にできる（群を受け持つプログラムがその細区分を外したときの、1 つのビードの面の専用プログラムなど）。`POST .../programs/{pid}/disable`（`groups`・`subgroups`、既定はすべて）で外せる。何も残らなければ `evaluated` に戻り、有効化をやり直せる。組み合わせるプログラムは、同じ軌跡（製品、フィールド、時間刻み、窓、フレーム数）を予測するものに限る。`POST /api/studies/{id}/predict` に `designs` を渡すと、設計ごとにその群・細区分を受け持つプログラムで予測する（各設計に `program_id`、受け持ちの一覧は `programs`）。どのプログラムも受け持たない設計は適用範囲外で、GP / POD + GP のベースラインだけを返す（最も早く有効になったプログラムの学習データで計算。`gp_from`）。受け持ちは有効化のときに管理者が決めたもので、予測のときに誤差を見てモデルを選ぶことはない。

worker は `python -I` で、空のディレクトリ、最小の環境変数、CPU 時間の上限、制限時間（`SIMKIVO_PROGRAM_FIT_TIMEOUT` 既定 600 秒、`SIMKIVO_PROGRAM_TIMEOUT` 120 秒）で動く。完全な隔離ではない（macOS ではネットワークとファイルシステムを閉じられない）。管理者のレビューと静的検査を合わせて守る。
