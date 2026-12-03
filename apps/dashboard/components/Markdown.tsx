import Link from "next/link";
import type { ReactNode } from "react";

// Small, safe Markdown subset for model output: headings, lists, tables, **bold**, `code`,
// [text](url) and bare dashboard paths (/runs/<id>, /compare?ids=...). No HTML is ever injected.

const INLINE = /(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\([^)\s]+\)|\/(?:runs\/[a-f0-9]{6,}|compare\?ids=[a-f0-9,]+|study\?[\w=&%.\-]+))/g;

function inline(text: string, key: string): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  let i = 0;
  for (const m of text.matchAll(INLINE)) {
    if (m.index! > last) out.push(text.slice(last, m.index));
    const t = m[0];
    const k = `${key}-${i++}`;
    if (t.startsWith("**")) out.push(<strong key={k}>{t.slice(2, -2)}</strong>);
    else if (t.startsWith("`")) {
      const body = t.slice(1, -1);
      // models often wrap dashboard paths in backticks: still make them links
      out.push(/^\/(runs\/[a-f0-9]{6,}|compare\?ids=[a-f0-9,]+|study\?[\w=&%.\-]+)$/.test(body)
        ? <Link key={k} href={body}>{body}</Link> : <code key={k}>{body}</code>);
    }
    else if (t.startsWith("[")) {
      const [, label, href] = t.match(/^\[([^\]]+)\]\(([^)]+)\)$/)!;
      out.push(href.startsWith("/") ? <Link key={k} href={href}>{label}</Link>
        : <a key={k} href={href} target="_blank" rel="noreferrer">{label}</a>);
    } else out.push(<Link key={k} href={t}>{t}</Link>);
    last = m.index! + t.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

export default function Markdown({ text }: { text: string }) {
  const lines = text.replace(/\r/g, "").split("\n");
  const blocks: ReactNode[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const k = `b${i}`;
    if (/^\s*\|.*\|\s*$/.test(line) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
      const cells = (l: string) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      const head = cells(line);
      const rows: string[][] = [];
      i += 2;
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) rows.push(cells(lines[i++]));
      blocks.push(
        <div key={k} className="table-wrap">
          <table className="data md-table">
            <thead><tr>{head.map((h, j) => <th key={j}>{inline(h, `${k}h${j}`)}</th>)}</tr></thead>
            <tbody>{rows.map((r, ri) => (
              <tr key={ri}>{r.map((c, j) => <td key={j} className={/^[-+‑]?[\d.,]+/.test(c.replace(/\*/g, "")) ? "num" : ""}>
                {inline(c, `${k}r${ri}c${j}`)}</td>)}</tr>
            ))}</tbody>
          </table>
        </div>,
      );
      continue;
    }
    if (/^#{1,4}\s/.test(line)) {
      blocks.push(<p key={k} className="md-h">{inline(line.replace(/^#+\s*/, ""), k)}</p>);
      i++;
      continue;
    }
    if (/^\s*([-*]|\d+\.)\s+/.test(line)) {
      const ordered = /^\s*\d+\./.test(line);
      const items: string[] = [];
      while (i < lines.length && /^\s*([-*]|\d+\.)\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*([-*]|\d+\.)\s+/, ""));
        i++;
      }
      const List = ordered ? "ol" : "ul";
      blocks.push(<List key={k}>{items.map((it, j) => <li key={j}>{inline(it, `${k}${j}`)}</li>)}</List>);
      continue;
    }
    if (line.trim() === "" || /^-{3,}$/.test(line.trim())) { i++; continue; }
    const para: string[] = [];
    while (i < lines.length && lines[i].trim() !== "" && !/^(#{1,4}\s|\s*([-*]|\d+\.)\s+|\s*\|)/.test(lines[i])) {
      para.push(lines[i++]);
    }
    blocks.push(<p key={k}>{para.flatMap((p, j) => (j ? [<br key={`br${j}`} />, ...inline(p, `${k}${j}`)] : inline(p, `${k}${j}`)))}</p>);
  }
  return <div className="md">{blocks}</div>;
}
