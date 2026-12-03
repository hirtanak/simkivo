import { Suspense } from "react";
import LoginView from "@/components/views/LoginView";

export default function Page() {
  return (
    <Suspense fallback={null}>
      <LoginView />
    </Suspense>
  );
}
