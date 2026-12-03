# Simkivo dashboard

[日本語](README.ja.md)

Next.js 16 (App Router) front end. The browser calls only `/api/*`, which Next.js forwards to the FastAPI backend (`services/api`). In production, `server.mjs` serves it over HTTPS with a client IP allowlist (see [docs/SETUP.md](../../docs/SETUP.md)).

| Page | Contents |
|---|---|
| `/` Runs | Run list with live state, per-product KPI columns, pick 2 to 8 runs to compare |
| `/runs/new` | Forms generated from the API's JSON Schemas (parameters and solver options), cost estimate on priced clusters |
| `/runs/[id]` | KPI tiles, live progress, charts, 3D views and animations, job output, core-hours |
| `/compare?ids=a,b` | KPI table with differences against the baseline, overlaid charts |
| `/study?product=...` | Design study: scatter with Pareto front, sensitivity per parameter, ranking |
| `/chat` | Chat assistant with approval cards |
| `/clusters` | Cluster list, cloud state and readiness check |

```bash
npm ci
npm run build
npm start                 # HTTPS server (server.mjs); normally via scripts/services.sh
npm run start:http        # plain HTTP on 127.0.0.1:3000, this machine only
npm run dev               # development
# backend URL: SIMKIVO_API_URL=http://127.0.0.1:8000 (default)
```

Never run `next start` on all interfaces: it would bypass HTTPS, the IP allowlist and the security headers.

## Design notes

- **Charts**: custom SVG components (`components/LineChart.tsx`, `ScatterChart.tsx`).
  - The palette has separate light and dark colours (`globals.css`).
  - Each chart has one axis per quantity, a crosshair tooltip, and a legend once there are two or more series.
  - Series of four or fewer get direct labels, and every chart can switch to a table view.
  - A series' colour is fixed per run, so reordering does not change colours.
- **3D**: three.js. The backend converts VTK results into triangle meshes (base64). Frames may carry their own topology (free surfaces, iso-surfaces) and a grey context mesh. Sequential quantities use a single-hue scale; signed ones such as Cp use a diverging scale with grey at zero.
- **Next.js 16 / cacheComponents**: components that use `useParams`, `useSearchParams` or `usePathname` sit inside `Suspense`.
- **Server-sent events**: the API sends `Cache-Control: no-transform`. Without it, Next.js compresses the stream and buffers events until the connection closes.
