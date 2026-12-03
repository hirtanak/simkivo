import { Suspense } from "react";
import NewRunView from "@/components/views/NewRunView";

export default function Page() {
  return (
    <Suspense fallback={<p className="muted">Loading…</p>}>
      <NewRunView />
    </Suspense>
  );
}
