"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import SchemaForm from "@/components/SchemaForm";
import { api, ApiError, type Cluster, type Product, type Run } from "@/lib/api";

export default function NewRunView() {
  const router = useRouter();
  const [products, setProducts] = useState<Product[]>([]);
  const [clusters, setClusters] = useState<Cluster[]>([]);
  const [productName, setProductName] = useState("");
  const [params, setParams] = useState<Record<string, unknown>>({});
  const [options, setOptions] = useState<Record<string, unknown>>({});
  const [cluster, setCluster] = useState("");
  const selected = clusters.find((c) => c.name === cluster);
  const [ntasks, setNtasks] = useState(4);
  const [label, setLabel] = useState("");
  const [walltime, setWalltime] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    Promise.all([api<Product[]>("/products"), api<Cluster[]>("/clusters")]).then(([p, c]) => {
      setProducts(p);
      setClusters(c);
      if (p[0]) choose(p[0]);
      if (c[0]) setCluster(c[0].name);
    }).catch((e) => setError(String(e)));
  }, []);

  function choose(p: Product) {
    setProductName(p.name);
    setParams(p.defaults.params);
    setOptions(p.defaults.options);
  }

  const product = products.find((p) => p.name === productName);
  const mesher = (options.mesher as string | undefined) ?? Object.keys(product?.meshers ?? {})[0];
  const noMesher = product?.meshers?.[mesher];

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      const run = await api<Run>("/runs", {
        method: "POST",
        body: JSON.stringify({ product: productName, cluster, ntasks, label, params, options,
                              walltime: walltime.trim() || null }),
      });
      router.push(`/runs/${run.id}`);
    } catch (e) {
      const d = e instanceof ApiError ? e.detail : String(e);
      setError(Array.isArray(d) ? d.map((x) => `${x.loc?.join(".")}: ${x.msg}`).join("\n") : String(d));
      setBusy(false);
    }
  }

  return (
    <>
      <div className="page-head"><h1>New run</h1></div>
      <div className="grid-2">
        <div className="card stack">
          <h2>Product</h2>
          <div className="row">
            {products.map((p) => (
              <button key={p.name} className={p.name === productName ? "primary" : ""} onClick={() => choose(p)}>
                {p.title}
              </button>
            ))}
          </div>
          {product && (
            <>
              <span className="muted">Solver: {product.solver}</span>
              {product.screening && <span className="secondary" style={{ fontSize: 13 }}>⚠ {product.screening}</span>}
              <SchemaForm schema={product.params_schema} value={params} onChange={setParams} />
            </>
          )}
        </div>
        <div className="stack">
          <div className="card stack">
            <h2>Run</h2>
            <label className="field">Label
              <input value={label} placeholder={productName} onChange={(e) => setLabel(e.target.value)} />
            </label>
            <div className="row" style={{ gap: 16 }}>
              <label className="field">Cluster
                <select value={cluster} onChange={(e) => setCluster(e.target.value)}>
                  {clusters.map((c) => {
                    const missing = !!product && !!c.solvers && !c.solvers.includes(product.solver);
                    return <option key={c.name} value={c.name} disabled={missing}>
                      {c.name} ({c.scheduler}){missing ? ` — no ${product!.solver}` : ""}</option>;
                  })}
                </select>
              </label>
              <label className="field">MPI ranks
                <input type="number" min={1} max={4096} value={ntasks}
                       onChange={(e) => setNtasks(Number(e.target.value))} />
              </label>
              {nodesHint(ntasks, selected?.max_tasks_per_node) && (
                <span className="secondary" style={{ fontSize: 13, alignSelf: "end" }}>{nodesHint(ntasks, selected?.max_tasks_per_node)}</span>
              )}
              <label className="field">Wall-clock limit
                <input value={walltime} placeholder={products.find((p) => p.name === productName)?.walltime ?? "HH:MM:SS"}
                       pattern="(\d+-)?\d{1,4}:[0-5]\d:[0-5]\d" title="HH:MM:SS (or D-HH:MM:SS)"
                       onChange={(e) => setWalltime(e.target.value)} style={{ width: 120 }} />
              </label>
            </div>
            {selected?.price_per_core_hour != null && (
              <p className="secondary num" style={{ margin: 0, fontSize: 13 }}>
                ≈ ${(selected.price_per_core_hour * ntasks).toFixed(2)} per hour of run time
                ({ntasks} ranks × ${selected.price_per_core_hour} / core-hour; head node not included)
              </p>
            )}
          </div>
          {product && (
            <div className="card stack">
              <h2>Solver options</h2>
              <SchemaForm schema={product.options_schema} value={options} onChange={setOptions} />
            </div>
          )}
          {noMesher && <p className="error card" role="alert">{noMesher}</p>}
          {error && <pre className="error card">{error}</pre>}
          <div><button className="primary" disabled={!product || !cluster || busy || !!noMesher} onClick={submit}>
            {busy ? "Submitting…" : "Build and submit"}
          </button></div>
        </div>
      </div>
    </>
  );
}

/** How the ranks land on the cluster's nodes (same count on each, as the API spreads them). */
function nodesHint(n: number, perNode: number | null | undefined): string | null {
  if (!perNode || n <= perNode) return null;
  let nodes = Math.ceil(n / perNode);
  while (n % nodes) nodes++;
  if (nodes > Math.ceil(n / perNode))
    return `does not split evenly over ${perNode}-core nodes: use ${Math.floor(n / perNode) * perNode} or ${Math.ceil(n / perNode) * perNode}`;
  return `${nodes} nodes × ${n / nodes} ranks`;
}
