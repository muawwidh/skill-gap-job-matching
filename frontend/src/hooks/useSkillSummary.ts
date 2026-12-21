import { useQueries, useQuery } from "@tanstack/react-query";

import { listCvSkillGroups, listCvs, listManualSkills } from "../api/documents";
import { summarizeSkills } from "../utils/skills";

/** Skills used for matching: the active CV's skill groups plus the skills added by hand. */
export function useSkillSummary(accessToken: string, enabled = true) {
  const cvs = useQuery({ queryKey: ["cvs"], queryFn: () => listCvs(accessToken), enabled });
  const manual = useQuery({ queryKey: ["manual-skills"], queryFn: () => listManualSkills(accessToken), enabled });
  const active = (cvs.data ?? []).filter((cv) => cv.is_active);
  const groups = useQueries({
    queries: active.map((cv) => ({
      queryKey: ["cv", cv.id, "skills", "groups"],
      queryFn: () => listCvSkillGroups(accessToken, cv.id),
      enabled,
    })),
  });
  const loading = cvs.isLoading || manual.isLoading || groups.some((query) => query.isLoading);
  const summary = loading
    ? null
    : summarizeSkills(
        active.map((cv, index) => ({ cvId: cv.id, groups: groups[index]?.data ?? [] })),
        manual.data ?? [],
      );
  return { cvs, manual, summary, loading, error: cvs.error ?? manual.error ?? groups.find((query) => query.error)?.error ?? null };
}
