# Simkivo dashboard

[English](README.md)

Next.js 16（App Router）のフロントエンド。ブラウザは `/api/*` だけを呼び、Next.js の rewrites で FastAPI バックエンド（`services/api`）へ中継する。

| 画面 | 内容 |
|---|---|
| `/` Runs | ラン一覧。状態は SSE で即時に反映。製品別の KPI 列、2〜8 件を選んで比較へ |
| `/runs/new` | API が返す JSON Schema からフォームを自動生成（パラメータとソルバー設定） |
| `/runs/[id]` | KPI タイル、グラフ（荷重-変位、エネルギー収支、Cd/Cl の収束）、3D 表示（変形アニメーション、塑性ひずみ・板厚・Cp）、ジョブ出力 |
| `/compare?ids=a,b` | ベースラインとの差分を色と矢印で表示した KPI 表、重ね合わせグラフ |
| `/study?product=...` | 設計スタディ：パレート最適付きの散布図、パラメータごとの感度、ランキング |
| `/chat` | 承認カード付きの Chat アシスタント |
| `/clusters` | クラスタの一覧、クラウドの状態、接続診断 |

```bash
npm ci
npm run build
npm start                 # HTTPS サーバー（server.mjs）。通常は scripts/services.sh から起動
npm run start:http        # 127.0.0.1:3000 の HTTP（このマシンからのみ）
npm run dev               # 開発用
# バックエンドの URL を変える場合: SIMKIVO_API_URL=http://host:8000
```

`next start` を全インターフェースで起動しないこと。HTTPS、接続元 IP の制限、セキュリティヘッダを迂回してしまう。

## 設計メモ

- **グラフ**：自作の SVG（`components/LineChart.tsx`）。dataviz の参照パレットを使い、ライト／ダークはそれぞれ専用の色を指定（`globals.css`）。1グラフ1軸、十字線ツールチップ、2系列以上で凡例、4系列以下で直接ラベル、表形式への切り替えに対応。系列の色はランに固定（比較画面では URL での並び順）で、並べ替えても色は変わらない。
- **3D**：three.js。バックエンドが VTK を三角形メッシュ（base64）に変換して返す。カラースケールは、塑性ひずみと板厚が単色相の連続スケール（青）、Cp が発散スケール（青・灰・赤、0 が灰）。
- **Next.js 16 / cacheComponents**：`useParams`、`useSearchParams`、`usePathname` を使うコンポーネントは `Suspense` の中に置く。
- **SSE**：API は `Cache-Control: no-transform` を返す。これがないと Next.js が gzip 圧縮して、イベントが接続終了までバッファされる。
