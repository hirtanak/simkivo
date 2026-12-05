import { Suspense } from "react";
import UsersView from "@/components/views/UsersView";

export default function Page() {
  return (
    <Suspense fallback={<p className="muted">Loading…</p>}>
      <UsersView />
    </Suspense>
  );
}
