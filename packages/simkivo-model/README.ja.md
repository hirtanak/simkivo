# simkivo-model

[English](README.md)

製品パラメータ（JSON）から、ソルバーに渡せるケースディレクトリを作る。CAD（CadQuery）→ メッシュ（Gmsh / snappyHexMesh）→ 入力デッキ → KPI 抽出。

| 製品 | CAD | メッシュ | ソルバー | KPI |
|---|---|---|---|---|
| `crashbox` 角管＋ビード（クラッシュトリガー） | CadQuery で中立面をロフト（ルールド面） | Gmsh で四角形シェル（ビード無しは 100% 四角形） | OpenCourant：固定壁＋移動壁（質量・初速度）＋自己接触 TYPE7。単位は g-mm-ms | 吸収エネルギー、圧壊量、ピーク荷重、平均荷重、CFE（平均荷重 / ピーク荷重） |
| `ahmed` Ahmed body | CadQuery（前端 R100、スラント角を可変） | クラスタ側の snappyHexMesh（motorBike チュートリアルの設定を流用） | OpenFOAM simpleFoam、kOmegaSST、移動地面 | Cd、Cl（最後の50反復の平均と標準偏差） |
| `motorbike-screen` チュートリアルの motorBike のウインドスクリーン | CadQuery のスクリーン（長さ・傾斜角・幅）で元のものを置き換え | snappyHexMesh | simpleFoam、部品ごとの力（スクリーン・ライダー・ヘルメット） | Cd、Cl、部品ごとの Cd |
| `motorbike-les` motorBike の非定常計算 | チュートリアルの形状 | snappyHexMesh、81 万セル | pimpleFoam の DDES、可変時間刻み | 平均・RMS の Cd、Cl、揚力の卓越周波数、ストローハル数 |
| `motorbike-splash` motorBike に水をかける | チュートリアルの形状 | 水面に合わせた動的細分化 | interFoam（VOF） | 下向き荷重のピーク、その時刻、力積 |
| `bench-beam` 先端荷重の片持ち梁（LLM ベンチ） | 直方体、平面応力 | blockMesh、深さ方向 20 セル | solidDisplacementFoam、残差で停止。実クラスタでは並列（1 ランクあたり 1000 セル以上）、開発用コンテナでは 1 ランク。反力はつり合いから | 先端変位、反力、根元のモーメント |
| `bench-channel` 平行平板間の層流（LLM ベンチ） | 2 次元の流路 | blockMesh | simpleFoam（層流） | 2 断面間の圧力損失、流量の収支 |
| `bench-cylinder` 円柱まわりの 2 次元層流（LLM ベンチ、DFG 2D-1） | 円柱のある流路 | Gmsh、境界層の四角形、1 セル押し出し、gmshToFoam | simpleFoam（層流）、放物線の入口 | Cd、Cl（代表速度・長さを指定）、奥行きあたりの力、前後の圧力差 |

```bash
simkivo-model schema crashbox                          # LLM ツールや UI フォーム向けの JSON Schema
simkivo-model crashbox -o runs/cb --params '{"thickness": 2.0, "beads": [{"z": 170}]}'
simkivo-model ahmed -o runs/a35 --params '{"slant_angle": 35}' --iterations 400
uv run python examples/p2_crashbox.py --cluster dev-slurm   # 3 案を構築 → 投入 → KPI
uv run python examples/p2_ahmed.py --cluster dev-pbs --angles 25 35
```

## 検証結果（2026-12-02、dev-cluster、4〜6 MPI）

### クラッシュボックス 60×60×200 mm、DP590 相当、50 kg / 10 m/s（2.5 kJ）

| 案 | 吸収エネルギー | 圧壊量 | ピーク荷重 | 平均荷重 | CFE |
|---|---|---|---|---|---|
| plain（t=1.6） | 2466 J | 24.0 mm | 212 kN | 103 kN | 0.48 |
| beads（z=170 は x 面、z=140 は y 面） | 2461 J | 53.3 mm | **103 kN** | 46 kN | 0.45 |
| t=2.0 | 2468 J | 16.5 mm | 273 kN | 149 kN | 0.55 |

- エネルギー収支は正常：衝突エネルギー 2.5 kJ の 98% をチューブが吸収し、残りは跳ね返り。
- beads の平均荷重 46 kN は、角管の逐次座屈の理論式（Wierzbicki–Abramowicz、9.56·σ0·t^(5/3)·C^(1/3) ≈ 45 kN）とよく一致する。
- ビードでピーク荷重が約半分になる。クラッシュトリガーの効果として妥当。
- Slurm と PBS で、すべての値がビット単位で一致した。

### Ahmed body（U=40 m/s、約20万セル、400 反復）

| スラント角 | Cd（計算） | Cd（実験、Ahmed 1984） | Cl（計算） |
|---|---|---|---|
| 25° | 0.281 | 0.285 | 0.276 |
| 35° | 0.283 | 0.260 | 0.092 |

**訂正（2026-12-02）**：以前は Cd≈0.17 と報告し、「メッシュが粗いため約40%低い」と説明していたが、これは誤りだった。原因は tutorial の controlDict が関数オブジェクトを**直接書いている**（`system/forceCoeffs` を読み込んでいない）ことで、U・Aref・lRef の上書きが反映されず、チュートリアルの値（U=20、Aref=0.75）で無次元化されていた。controlDict の `functions/forceCoeffs1` を書き換えるよう修正し、反映されたかを実行前に確認する処理も加えた。25° は実験値と 2% 以内で一致。35° は高めに出ており、30° 付近の抵抗の急変を RANS で再現しにくいことによる既知の傾向。

### motorBike ウインドスクリーン（B1、10 案 DOE、U=20 m/s、約36万セル、500 反復）

チュートリアルの motorBike に付いているウインドシールド（`windshield%26`）を外し、CadQuery でパラメータ化したスクリーン（長さ・傾斜角・幅）に差し替えた。ラテン超方格法で 10 案を作り、ヘルメットとの間隔 5 cm 以上を制約とした。

| 案 | 長さ (m) | 傾斜角 (°) | 幅 (m) | Cd | ヘルメット Cd |
|---|---|---|---|---|---|
| 元のスクリーン（基準） | – | – | – | 0.415 | 0.0017 |
| D05（Cd 最小） | 0.11 | 52 | 0.37 | **0.413** | 0.0016 |
| D10（パレート最適） | 0.32 | 48 | 0.40 | 0.481 | 0.0008 |
| D04（遮風が最大） | 0.34 | 36 | 0.36 | 0.508 | **-0.0057** |

- 抵抗と遮風（ヘルメットへの風当たり）は**トレードオフ**の関係。スクリーンが長く立っているほど全体の Cd は上がるが、ヘルメットは負圧の後流に入って前に引かれる（ヘルメット Cd が負）。
- 1 ケース約 3〜5 分（PBS、4 並列）。結果は Dashboard の `/study?product=motorbike_screen` で、散布図・パレート図・感度・ランキングとして見られる。

### motorBike に水をかける（C1、interFoam、物理時間 2 秒）

チュートリアルの `interFoam/RAS/motorBike` が元。幅 1 m・長さ 2 m・厚さ 0.25 m の水の塊（約 500 kg）を、高さ 1.5 m からバイクの上に落とす。

| 項目 | 値 |
|---|---|
| 下向きの荷重のピーク（バイク＋ライダー） | 3.13 kN（t=0.33 s） |
| 下向きの荷重のピーク（ライダー） | 1.24 kN（t=0.24 s） |
| 力積（バイク＋ライダー） | 430 N·s |
| 最終セル数（動的細分化） | 72,958 |
| 計算時間（Slurm、5 並列） | 24 分 |

- t≈0.6 s に上向きの荷重（最大 4 kN）が出る。床で跳ね返った水が車体の下面に当たるためとみられる。
- 水の塊の位置・高さ・厚さ、細分化の上限は `simkivo-model motorbike-splash --params` で変えられる。

## 注意

- ジョブの作業ディレクトリは投入ごとに一意（`<name>-YYYYmmdd-HHMMSS-xxxx`）。同じディレクトリを再利用すると、OpenFOAM の RunFunctions が既にログのある工程を飛ばし、**古い結果を成功として返す**。実行スクリプト側でも、log.* があれば実行を拒否する。
