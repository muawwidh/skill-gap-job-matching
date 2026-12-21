import { apiRequest } from "./client";
import type {
  CandidateSkill,
  CandidateSkillGroup,
  CvDocument,
  Job,
  JobPayload,
  JobPool,
  JobMatch,
  JobSkill,
  ManualSkill,
  MatchingProfile,
  ProfileLanguage,
  RecommendationList,
  SkillGaps,
  SystemOverview,
} from "../types/documents";

export function pasteCv(accessToken: string, text: string, consentToProcess: boolean) {
  return apiRequest<CvDocument>("/cvs/paste", {
    method: "POST",
    accessToken,
    body: JSON.stringify({
      text,
      original_filename: "pasted-cv.txt",
      consent_to_process: consentToProcess,
    }),
  });
}

export function uploadCv(accessToken: string, file: File, consentToProcess: boolean) {
  const formData = new FormData();
  formData.append("file", file);
  formData.append("consent_to_process", String(consentToProcess));
  return apiRequest<CvDocument>("/cvs/upload", {
    method: "POST",
    accessToken,
    body: formData,
  });
}

export function listCvs(accessToken: string) {
  return apiRequest<CvDocument[]>("/cvs", { accessToken });
}

/** Deletes a CV; `removeWorkEntries` also removes the work entries taken from it. */
export function deleteCv(accessToken: string, cvId: string, removeWorkEntries: boolean) {
  return apiRequest<void>(`/cvs/${cvId}?remove_work_entries=${removeWorkEntries}`, { method: "DELETE", accessToken });
}

/** Uses this CV for matching. */
export function activateCv(accessToken: string, cvId: string) {
  return apiRequest<CvDocument>(`/cvs/${cvId}/active`, { method: "PUT", accessToken });
}

export function getMatchingProfile(accessToken: string) {
  return apiRequest<MatchingProfile>("/candidates/me/matching-profile", { accessToken });
}

export function createJob(accessToken: string, payload: JobPayload) {
  return apiRequest<Job>("/jobs", {
    method: "POST",
    accessToken,
    body: JSON.stringify(payload),
  });
}

export function listJobs(accessToken: string) {
  return apiRequest<Job[]>("/jobs", { accessToken });
}

export function archiveJob(accessToken: string, jobId: string) {
  return apiRequest<Job>(`/jobs/${jobId}/archive`, {
    method: "POST",
    accessToken,
  });
}

export function listCvSkillGroups(accessToken: string, cvId: string) {
  return apiRequest<CandidateSkillGroup[]>(`/cvs/${cvId}/skill-groups`, { accessToken });
}

export function reviewCvSkills(accessToken: string, cvId: string, skills: CandidateSkill[]) {
  return apiRequest<CandidateSkill[]>(`/cvs/${cvId}/extracted-skills`, {
    method: "PUT",
    accessToken,
    body: JSON.stringify({
      skills: skills.map((skill) => ({
        id: skill.id,
        raw_text: skill.raw_text,
        normalized_text: skill.normalized_text,
        skill_type: skill.skill_type,
        evidence_sentence: skill.evidence_sentence,
        review_status: skill.review_status,
      })),
    }),
  });
}

export function listJobSkills(accessToken: string, jobId: string) {
  return apiRequest<JobSkill[]>(`/jobs/${jobId}/extracted-skills`, { accessToken });
}

export const RECOMMENDATION_PAGE_SIZES = [10, 25, 50] as const;

export function listRecommendations(accessToken: string, page = 1, pageSize = 10) {
  return apiRequest<RecommendationList>(`/matches/recommendations?page=${page}&page_size=${pageSize}`, { accessToken });
}

export function refreshRecommendations(accessToken: string, page = 1, pageSize = 10) {
  return apiRequest<RecommendationList>(`/matches/recommendations/refresh?page=${page}&page_size=${pageSize}`, {
    method: "POST",
    accessToken,
  });
}

export function setHideBelowExperience(accessToken: string, value: boolean) {
  return apiRequest<{ hide_below_experience: boolean }>("/matches/preferences", {
    method: "PUT",
    accessToken,
    body: JSON.stringify({ hide_below_experience: value }),
  });
}

/** Adds a skill by hand. */
export function addManualSkill(accessToken: string, label: string) {
  return apiRequest<CandidateSkill>("/candidates/me/manual-skills", {
    method: "POST",
    accessToken,
    body: JSON.stringify({ label }),
  });
}

export function removeManualSkill(accessToken: string, skillId: string) {
  return apiRequest<void>(`/candidates/me/manual-skills/${skillId}`, { method: "DELETE", accessToken });
}

/** Languages on My profile, without rejected ones. */
export function listLanguages(accessToken: string) {
  return apiRequest<ProfileLanguage[]>("/candidates/me/languages", { accessToken });
}

export function addLanguage(accessToken: string, name: string, level: string | null) {
  return apiRequest<ProfileLanguage>("/candidates/me/languages", {
    method: "POST",
    accessToken,
    body: JSON.stringify({ name, level }),
  });
}

/** Confirms or rejects a language found in a CV. */
export function reviewLanguage(accessToken: string, id: string, decision: "approved" | "rejected") {
  return apiRequest<ProfileLanguage>(`/candidates/me/languages/${id}/review`, {
    method: "PUT",
    accessToken,
    body: JSON.stringify({ decision }),
  });
}

export function removeLanguage(accessToken: string, id: string) {
  return apiRequest<void>(`/candidates/me/languages/${id}`, { method: "DELETE", accessToken });
}

export function getSkillGaps(accessToken: string) {
  return apiRequest<SkillGaps>("/matches/skill-gaps", { accessToken });
}

export function getJobPool(accessToken: string) {
  return apiRequest<JobPool>("/matches/job-pool", { accessToken });
}

export function listManualSkills(accessToken: string) {
  return apiRequest<ManualSkill[]>("/candidates/me/manual-skills", { accessToken });
}

/** One job's coverage, including the candidate's skills the job does not ask for. */
export function getJobMatch(accessToken: string, jobId: string) {
  return apiRequest<JobMatch>(`/matches/jobs/${jobId}`, { accessToken });
}

export function getSystemOverview(accessToken: string) {
  return apiRequest<SystemOverview>("/admin/overview", { accessToken });
}

export function reviewJobSkill(accessToken: string, jobId: string, skill: JobSkill, reviewStatus: "approved" | "rejected") {
  return apiRequest<JobSkill>(`/jobs/${jobId}/extracted-skills/${skill.id}`, {
    method: "PUT",
    accessToken,
    body: JSON.stringify({
      raw_text: skill.raw_text,
      normalized_text: skill.normalized_text,
      skill_type: skill.skill_type,
      requirement_type: skill.requirement_type,
      evidence_sentence: skill.evidence_sentence,
      review_status: reviewStatus,
    }),
  });
}

export type JobImportRun = {
  status: string;
  created_at: string;
  finished_at?: string;
  fetched?: number;
  selected?: number;
  outcomes?: Record<string, number>;
  skipped_language?: Record<string, number>;
  skipped_location?: number;
  archived_not_seen?: number;
  archived_over_cap?: number;
  archived_over_source_share?: number;
  over_source_share_not_imported?: number;
  active_live_jobs_by_source?: Record<string, number>;
  active_live_jobs?: number;
  sources?: Record<string, { fetched: number; requests: number; errors: string[] }>;
};

export function getJobImportStatus(accessToken: string) {
  return apiRequest<{ running: boolean; runs: JobImportRun[] }>("/admin/job-import", { accessToken });
}

export function startJobImport(accessToken: string) {
  return apiRequest<{ started: boolean }>("/admin/job-import", { method: "POST", accessToken });
}
