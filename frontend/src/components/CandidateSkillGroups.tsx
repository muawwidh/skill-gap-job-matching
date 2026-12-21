import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Save, X } from "lucide-react";
import { useState } from "react";

import { listCvSkillGroups, reviewCvSkills } from "../api/documents";
import type { CandidateSkill } from "../types/documents";
import { LoadingBlock } from "../ui/Feedback";

/** Describes how a skill entered the profile. */
export function skillSourceLabel(source: string): string {
  if (source === "extraction") return "extracted";
  if (source === "manual_review") return "manual";
  return source.replace(/_/g, " ");
}

export function CandidateSkillGroups({ accessToken, cvId }: { accessToken: string; cvId: string }) {
  const cache = useQueryClient();
  const [drafts, setDrafts] = useState<Record<string, Partial<CandidateSkill>>>({});
  const [saved, setSaved] = useState(false);
  const query = useQuery({
    queryKey: ["cv", cvId, "skills", "groups"],
    queryFn: () => listCvSkillGroups(accessToken, cvId),
    refetchOnWindowFocus: "always",
    refetchInterval: 30000,
  });
  const save = useMutation({
    mutationFn: () => reviewCvSkills(accessToken, cvId,
      (query.data ?? []).flatMap((group) => group.occurrences.map((item) => ({ ...item, ...drafts[item.id] })))),
    onSuccess: async () => {
      setDrafts({});
      setSaved(true);
      await cache.invalidateQueries({ queryKey: ["cv", cvId, "skills"] });
      await cache.invalidateQueries({ queryKey: ["taxonomy"] });
      await cache.invalidateQueries({ queryKey: ["matching-profile"] });
      await cache.invalidateQueries({ queryKey: ["recommendations"] });
      await cache.invalidateQueries({ queryKey: ["languages"] });
    },
  });
  function edit(id: string, patch: Partial<CandidateSkill>) {
    setSaved(false);
    setDrafts((current) => ({ ...current, [id]: { ...current[id], ...patch } }));
  }
  if (query.isLoading) return <LoadingBlock label="Loading skills" />;
  return <section className="mt-4 border-t border-line pt-4">
    <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
      <h3 className="text-sm font-semibold">Skills and indicators</h3>
      <button type="button" disabled={save.isPending || query.isFetching || !Object.keys(drafts).length}
        onClick={() => save.mutate()} className="inline-flex items-center gap-2 rounded-lg bg-ocean px-3 py-2 text-sm text-white disabled:opacity-50">
        <Save size={16} />{save.isPending ? "Saving..." : "Save review"}
      </button>
    </div>
    {query.error || save.error ? <p role="alert" className="text-sm text-miss-text">{(query.error ?? save.error)?.message}</p> : null}
    {saved ? <p role="status" className="mb-2 text-sm text-ocean">Review saved.</p> : null}
    {Object.keys(drafts).length ? <p role="status" className="mb-2 text-sm text-caution-text">Unsaved review changes</p> : null}
    {!query.data?.length && !query.error ? <p className="text-sm text-muted">No skills or indicators extracted yet.</p> : null}
    <div className="divide-y divide-line">{query.data?.map((group) => {
      const occurrences = group.occurrences.map((item) => ({ ...item, ...drafts[item.id] }));
      const changedText = group.occurrences.some((item) => drafts[item.id]?.raw_text !== undefined && drafts[item.id].raw_text !== item.raw_text);
      const counts = occurrences.reduce<Record<string, number>>((result, item) => {
        result[item.review_status] = (result[item.review_status] ?? 0) + 1; return result;
      }, {});
      return <details key={group.key} className="py-3">
        <summary className="cursor-pointer break-words text-sm">
          <span className="font-semibold">{changedText ? "Unsaved skill correction" : group.label}</span>
          <span className="ml-2 text-muted">{occurrences.length} occurrence{occurrences.length === 1 ? "" : "s"}</span>
          <span className="mt-1 block text-xs text-muted">{changedText ? "Taxonomy link will be cleared for corrected occurrences" : group.taxonomy
            ? `Taxonomy-linked: ${group.taxonomy.source} ${group.taxonomy.version} · ${group.taxonomy.external_id}`
            : `Unlinked · ${occurrences[0].skill_type.replace(/_/g, " ")}`}</span>
          <span className="mt-1 block text-xs text-muted">
            {Object.keys(counts).length > 1 ? "Mixed extraction review · " : "Extraction review · "}
            {Object.entries(counts).map(([status, count]) => `${count} ${status}`).join(" · ")}
            {` · ${counts.approved ?? 0} confirmed support`}
          </span>
        </summary>
        <ul className="mt-3 divide-y divide-line">{occurrences.map((item) => <li key={item.id} className="py-3">
          <div className="flex flex-wrap items-center gap-2">
            <input aria-label={`Skill occurrence ${item.id}`} value={item.raw_text} disabled={save.isPending}
              className="w-full min-w-0 rounded-lg border border-line px-2 py-1 text-sm sm:w-64"
              onChange={(event) => edit(item.id, { raw_text: event.target.value, normalized_text: event.target.value.toLowerCase() })} />
            <span className="text-xs text-muted">{item.skill_type} · {skillSourceLabel(item.source)} · {item.review_status}</span>
          </div>
          <p className="my-2 whitespace-pre-wrap break-words text-sm text-muted">{item.evidence_sentence || "No evidence text"}</p>
          <div className="flex flex-wrap gap-2">
            <button type="button" aria-label={`Approve occurrence ${item.id}`} disabled={save.isPending}
              aria-pressed={item.review_status === "approved"} onClick={() => edit(item.id, { review_status: "approved" })}
              className="inline-flex items-center gap-1 rounded-lg border border-line px-2 py-1 text-sm text-ocean"><Check size={16} />Correct</button>
            <button type="button" aria-label={`Reject occurrence ${item.id}`} disabled={save.isPending}
              aria-pressed={item.review_status === "rejected"} onClick={() => edit(item.id, { review_status: "rejected" })}
              className="inline-flex items-center gap-1 rounded-lg border border-line px-2 py-1 text-sm text-miss-text"><X size={16} />Wrong</button>
          </div>
        </li>)}</ul>
      </details>;
    })}</div>
  </section>;
}
