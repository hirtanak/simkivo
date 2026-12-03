import { Suspense } from "react";
import StudyView from "@/components/views/StudyView";

export default function Page() {
  return (
    <Suspense fallback={<p className="muted">Loading…</p>}>
      <StudyView />
    </Suspense>
  );
}
