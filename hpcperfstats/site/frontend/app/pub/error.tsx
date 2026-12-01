"use client";

import RouteErrorFallback from "@/components/RouteErrorFallback";

export default function PubError({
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
      heading="Dashboard error"
      fallbackMessage="Something went wrong loading this public page."
    />
  );
}
