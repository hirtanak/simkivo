import { Suspense } from "react";
import TerminalView from "@/components/views/TerminalView";

export default function Page() {
  // useSearchParams() suspends under cacheComponents
  return (
    <Suspense fallback={<p className="muted">Loading…</p>}>
      <TerminalView />
    </Suspense>
  );
}
