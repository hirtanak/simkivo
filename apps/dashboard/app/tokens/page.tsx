import { Suspense } from "react";
import TokensView from "@/components/views/TokensView";

export default function Page() {
  return (
    <Suspense fallback={<p className="muted">Loading…</p>}>
      <TokensView />
    </Suspense>
  );
}
