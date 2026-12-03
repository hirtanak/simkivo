"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useEffect } from "react";
import { api, type Study } from "@/lib/api";

/** v0.1.0 links (`/study?product=..&prefix=..`, e.g. in old chats) open the matching study. */
export default function StudyView() {
  const params = useSearchParams();
  const router = useRouter();
  useEffect(() => {
    const product = params.get("product"), prefix = params.get("prefix");
    api<Study[]>("/studies").then((all) => {
      const hit = all.find((s) => (!product || s.product === product) && (!prefix || s.name === prefix));
      router.replace(hit && (prefix || all.filter((s) => s.product === product).length === 1)
        ? `/studies?id=${hit.id}` : "/studies");
    }).catch(() => router.replace("/studies"));
  }, [params, router]);
  return <p className="muted">Opening the study…</p>;
}
