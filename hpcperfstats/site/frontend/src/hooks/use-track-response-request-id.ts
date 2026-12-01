"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { rememberResponseRequestId } from "@/utils/request-id";

/**
 * Remember the `X-Request-ID` of every successful query and mutation response,
 * so the route error boundaries can show the id of the last API call.
 */
export function useTrackResponseRequestId(): void {
  const queryClient = useQueryClient();
  useEffect(() => {
    const stopQueries = queryClient.getQueryCache().subscribe((event) => {
      if (event.type === "updated" && event.action.type === "success") {
        rememberResponseRequestId(event.query.state.data);
      }
    });
    const stopMutations = queryClient.getMutationCache().subscribe((event) => {
      if (event.type === "updated" && event.action.type === "success") {
        rememberResponseRequestId(event.mutation.state.data);
      }
    });
    return () => {
      stopQueries();
      stopMutations();
    };
  }, [queryClient]);
}
