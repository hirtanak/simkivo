import { Suspense } from "react";
import StudiesView from "@/components/views/StudiesView";

export default function Page() {
  return (
    <Suspense fallback={<p className="muted">Loading…</p>}>
      <StudiesView />
    </Suspense>
  );
}
