import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileText } from "lucide-react";

import { activateCv, listCvs } from "../api/documents";
import { ErrorText } from "../ui/Feedback";
import { Tip } from "../ui/Tip";

export const ACTIVE_CV_TIP = "Matching uses this CV's confirmed skills and languages, the skills and languages you added, and your work entries (except those taken from other CVs).";

/** Switches the active CV; every candidate view depends on it, so all queries are refreshed. */
export function useActivateCv(accessToken: string, onDone?: () => void) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (cvId: string) => activateCv(accessToken, cvId),
    onSuccess: () => {
      onDone?.();
      return queryClient.invalidateQueries();
    },
  });
}

/** Active CV selector; a native select, for keyboard and screen-reader support. */
export function MatchingWith({ accessToken, onChanged }: { accessToken: string; onChanged?: () => void }) {
  const cvs = useQuery({ queryKey: ["cvs"], queryFn: () => listCvs(accessToken) });
  const activate = useActivateCv(accessToken, onChanged);
  const list = cvs.data ?? [];
  const active = list.find((cv) => cv.is_active);
  if (!active) return null;
  return (
    <span className="flex flex-col gap-1">
      <span className="flex items-center gap-1.5">
        {list.length > 1 ? (
          <label className="flex items-center gap-2 text-sm text-ink">
            Matching with
            <select
              className="field max-w-[14rem] py-1.5"
              disabled={activate.isPending}
              onChange={(event) => activate.mutate(event.target.value)}
              value={active.id}
            >
              {list.map((cv) => <option key={cv.id} value={cv.id}>{cv.original_filename}</option>)}
            </select>
          </label>
        ) : (
          <span className="flex items-center gap-1.5 text-sm text-ink">
            Matching with <FileText size={14} aria-hidden="true" /> <span className="max-w-[14rem] truncate font-medium">{active.original_filename}</span>
          </span>
        )}
        <Tip label="About the active CV" align="right">{ACTIVE_CV_TIP}</Tip>
      </span>
      {activate.isPending ? <span role="status" className="text-xs text-muted">Updating…</span> : null}
      <ErrorText error={activate.error} />
    </span>
  );
}
