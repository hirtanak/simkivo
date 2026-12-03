import { Suspense } from "react";
import ChatView from "@/components/views/ChatView";

export default function Page() {
  return (
    <Suspense fallback={<p className="muted">Loading…</p>}>
      <ChatView />
    </Suspense>
  );
}
