"use client";

import { suggest } from "@/components/TabComplete";
import type { JsonSchema } from "@/lib/api";

type Value = Record<string, unknown>;

function resolve(s: JsonSchema, root: JsonSchema): JsonSchema {
  if (s.$ref) {
    const name = s.$ref.split("/").pop()!;
    return resolve(root.$defs?.[name] ?? {}, root);
  }
  if (s.anyOf) {
    const nonNull = s.anyOf.find((x) => x.type !== "null");
    return nonNull ? { ...resolve(nonNull, root), description: s.description, default: s.default } : s;
  }
  return s;
}

function choices(s: JsonSchema): string[] | null {
  if (s.enum) return s.enum.map(String);
  const m = s.pattern?.match(/^\^\(([^)]+)\)\$$/);
  return m ? m[1].split("|") : null;
}

function title(key: string, s: JsonSchema): string {
  // pydantic auto-titles ("Element Size Mm", class names) read worse than the key itself
  const auto = key.split("_").map((w) => w[0]?.toUpperCase() + w.slice(1)).join(" ");
  if (s.title && s.title !== auto && !/^[A-Z][a-z]+[A-Z]/.test(s.title)) return s.title;
  const k = key.replace(/_/g, " ");
  return k[0].toUpperCase() + k.slice(1);
}

function defaultsFor(s: JsonSchema, root: JsonSchema): Value {
  const out: Value = {};
  for (const [k, p] of Object.entries(resolve(s, root).properties ?? {})) {
    const r = resolve(p, root);
    if (p.default !== undefined) out[k] = p.default;
    else if (r.type === "object") out[k] = defaultsFor(r, root);
  }
  return out;
}

export default function SchemaForm({ schema, value, onChange, root }: {
  schema: JsonSchema; value: Value; onChange: (v: Value) => void; root?: JsonSchema;
}) {
  const top = root ?? schema;
  const s = resolve(schema, top);
  const set = (k: string, v: unknown) => onChange({ ...value, [k]: v });

  return (
    <div className="stack" style={{ gap: 12 }}>
      {Object.entries(s.properties ?? {}).map(([key, raw]) => {
        const p = { ...resolve(raw, top), title: raw.title };
        const v = value?.[key];
        if (p.type === "object") {
          return (
            <fieldset key={key} style={{ border: "1px solid var(--grid)", borderRadius: 6, padding: "8px 12px" }}>
              <legend className="secondary" style={{ fontSize: 13 }}>{title(key, p)}</legend>
              <SchemaForm schema={p} root={top} value={(v as Value) ?? {}} onChange={(nv) => set(key, nv)} />
            </fieldset>
          );
        }
        if (p.type === "array" && p.prefixItems) {
          // fixed-length tuple, e.g. refinement levels (min, max): one input per slot
          const vals = (v as unknown[]) ?? [];
          return (
            <label key={key} className="field">
              {title(key, p)}
              <span className="row" style={{ gap: 6 }}>
                {p.prefixItems.map((slot, i) => (
                  <Scalar key={i} s={resolve(slot, top)} v={vals[i]}
                          onChange={(nv) => set(key, p.prefixItems!.map((_, j) => (j === i ? nv : vals[j])))} />
                ))}
              </span>
              {p.description && <span className="hint">{p.description}</span>}
            </label>
          );
        }
        if (p.type === "array" && p.items) {
          const item = resolve(p.items, top);
          const rows = (v as Value[]) ?? [];
          const cols = Object.entries(item.properties ?? {});
          return (
            <div key={key} className="stack" style={{ gap: 6 }}>
              <span className="secondary" style={{ fontSize: 13 }}>{title(key, p)}</span>
              {rows.length > 0 && (
                <table className="data" style={{ width: "auto" }}>
                  <thead><tr>{cols.map(([ck, cs]) => <th key={ck}>{title(ck, resolve(cs, top))}</th>)}<th /></tr></thead>
                  <tbody>
                    {rows.map((row, i) => (
                      <tr key={i}>
                        {cols.map(([ck, cs]) => (
                          <td key={ck}>
                            <Scalar s={resolve(cs, top)} v={row[ck]}
                                    onChange={(nv) => set(key, rows.map((r, j) => (j === i ? { ...r, [ck]: nv } : r)))} />
                          </td>
                        ))}
                        <td><button className="ghost" onClick={() => set(key, rows.filter((_, j) => j !== i))}
                                    aria-label="Remove row">×</button></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              <div><button onClick={() => set(key, [...rows, defaultsFor(item, top)])}>+ Add {title(key, p).replace(/s$/, "")}</button></div>
            </div>
          );
        }
        return (
          <label key={key} className="field">
            {title(key, p)}
            <Scalar s={p} v={v} onChange={(nv) => set(key, nv)} />
            {p.description && <span className="hint">{p.description}</span>}
          </label>
        );
      })}
    </div>
  );
}

function Scalar({ s, v, onChange }: { s: JsonSchema; v: unknown; onChange: (v: unknown) => void }) {
  const opts = choices(s);
  if (opts) {
    return (
      <select value={String(v ?? opts[0])} onChange={(e) => onChange(e.target.value)}>
        {opts.map((o) => <option key={o}>{o}</option>)}
      </select>
    );
  }
  if (s.type === "number" || s.type === "integer") {
    return (
      <input type="number" step={s.type === "integer" ? 1 : "any"} value={v === undefined || v === null ? "" : String(v)}
             min={s.minimum ?? s.exclusiveMinimum} max={s.maximum ?? s.exclusiveMaximum}
             onChange={(e) => onChange(e.target.value === "" ? undefined : Number(e.target.value))} />
    );
  }
  if (s.type === "boolean") {
    return <input type="checkbox" checked={Boolean(v)} onChange={(e) => onChange(e.target.checked)} />;
  }
  return <input type="text" value={String(v ?? "")} onChange={(e) => onChange(e.target.value)}
                {...suggest([typeof s.default === "string" ? s.default : null])} />;
}
