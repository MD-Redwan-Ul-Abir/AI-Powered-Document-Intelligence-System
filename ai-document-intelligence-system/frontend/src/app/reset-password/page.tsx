import { Suspense } from "react";

import { Skeleton } from "@/components/ui";
import { ResetPasswordForm } from "@/features/auth/ResetPasswordForm";

export default function ResetPasswordPage() {
  return (
    <Suspense
      fallback={
        <div className="mx-auto max-w-md px-4 py-16 space-y-4">
          <Skeleton className="h-10 w-48 mx-auto" />
          <Skeleton className="h-72 w-full" />
        </div>
      }
    >
      <ResetPasswordForm />
    </Suspense>
  );
}
