import { keepPreviousData } from "@tanstack/react-query";
import { usePowerEfficiencyRetrieve } from "@/api/generated/monitor/monitor";
import { getErrorMessage } from "@/api/get-error-message";
import { selectOrvalData } from "@/api/orval-response";
import type {
  PowerEfficiencyBucketChoice,
  PowerEfficiencySectionData,
  PowerEfficiencySectionName,
} from "@/types/view-models";

export type UsePowerEfficiencySectionOptions = {
  days: number;
  bucket: PowerEfficiencyBucketChoice;
  /** False until the section is shown (lazy sections) or for non-staff sessions. */
  enabled: boolean;
};

/**
 * One section of the staff Power Usage and Efficiency of Computation page
 * (`GET /api/power_efficiency/?section=`). Each section is its own query, so a
 * failed section leaves the others on screen.
 */
export function usePowerEfficiencySection<S extends PowerEfficiencySectionName>(
  section: S,
  { days, bucket, enabled }: UsePowerEfficiencySectionOptions,
) {
  const { data, error, isLoading, isFetching, refetch } = usePowerEfficiencyRetrieve(
    { section, days, bucket },
    {
      query: {
        enabled,
        placeholderData: keepPreviousData,
        select: selectOrvalData,
      },
    },
  );
  const sectionData =
    data?.section === section ? (data as PowerEfficiencySectionData<S>) : null;
  const initialLoading = enabled && isLoading && sectionData == null;
  const sectionBusy = enabled && isFetching && !isLoading && sectionData != null;
  return {
    data: sectionData,
    error: error ? getErrorMessage(error, "Unable to load power and efficiency data.") : null,
    initialLoading,
    sectionBusy,
    refetch,
  };
}
