"use client";

import RouteErrorFallback from "@/components/RouteErrorFallback";

export default function MachineError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  return (
    <RouteErrorFallback
      error={error}
      reset={reset}
      heading="Page error"
      fallbackMessage="Something went wrong loading this page."
    />
  );
}
