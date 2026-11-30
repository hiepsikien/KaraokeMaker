import { Suspense } from "react";

import { SuiteWorkspace } from "@/components/suite/suite-workspace";

export default function SuitePage() {
  return (
    <Suspense fallback={<p className="py-10 text-sm text-[var(--muted)]">Đang mở tổ khúc…</p>}>
      <SuiteWorkspace />
    </Suspense>
  );
}
