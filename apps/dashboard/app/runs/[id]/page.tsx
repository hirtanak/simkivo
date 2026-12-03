import { Suspense } from "react";
import RunDetailView from "@/components/views/RunDetailView";

export default function Page() {
  // useParams() suspends for request-time params under cacheComponents
  return (
    <Suspense fallback={<p className="muted">Loading…</p>}>
      <RunDetailView />
    </Suspense>
  );
}
