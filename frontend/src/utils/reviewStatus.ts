// Must match NON_LIVE_SOURCES in the backend.
const NON_LIVE_JOB_SOURCES = new Set(["manual", "evaluation"]);

export const AUTOMATIC_TOOLTIP = "Automatic: extracted from the live job posting, not reviewed by staff";
export const AUTOMATIC_LINK_TOOLTIP = "Automatic: suggested for a live job posting, not reviewed by staff";

export function isLiveJobSource(source: string | null | undefined): boolean {
  return Boolean(source) && !NON_LIVE_JOB_SOURCES.has(source as string);
}

/** Label for a review status; pending live-job items read "automatic". */
export function reviewStatusLabel(status: string, liveJob = false): string {
  return liveJob && status === "pending" ? "automatic" : status;
}
