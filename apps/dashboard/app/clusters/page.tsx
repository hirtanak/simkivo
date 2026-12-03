import { Suspense } from "react";
import ClustersView from "@/components/views/ClustersView";

export default function Page() {
  return (
    <Suspense fallback={<p className="muted">Loading…</p>}>
      <ClustersView />
    </Suspense>
  );
}
