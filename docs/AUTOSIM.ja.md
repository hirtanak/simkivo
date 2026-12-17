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
- `--pred NAME=PATH`：bundle の順に並べた予測 `[設計, フレーム, フィールド]`。`--baseline gp`：train で学習した KPI の GP と、反力の時刻歴の POD（8 モード）+ GP。`--groups subgroup` はビードの面で群を細かく分ける。`--split val|test|val+test|all`、`--json`。

AutoSim のプログラムを Simkivo で実行する機能はまだない。保存した予測を採点する。
