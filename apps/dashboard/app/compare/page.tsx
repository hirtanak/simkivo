import { Suspense } from "react";
import CompareView from "@/components/views/CompareView";

export default function Page() {
  return (
    <Suspense fallback={<p className="muted">Loading…</p>}>
      <CompareView />
    </Suspense>
  );
}
