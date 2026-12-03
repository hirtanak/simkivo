import { Suspense } from "react";
import RunsView from "@/components/views/RunsView";

export default function Page() {
  return (
    <Suspense fallback={<p className="muted">Loading…</p>}>
      <RunsView />
    </Suspense>
  );
}
