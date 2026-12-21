import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileUp, Search } from "lucide-react";
import { FormEvent, useState } from "react";
import { Navigate } from "react-router-dom";

import {
  importTaxonomyRelease,
  listTaxonomyMappings,
  listTaxonomyVersions,
  searchTaxonomy,
} from "../api/taxonomy";
import { useAuth } from "../features/auth/AuthProvider";
import { TaxonomyReviewPanel } from "../components/TaxonomyReviewPanel";
import { Tip } from "../ui/Tip";

type ImportSource = "esco" | "onet" | "mappings";

export function TaxonomyPage() {
  const { accessToken, user } = useAuth();
  const queryClient = useQueryClient();
  const [query, setQuery] = useState("");
  const [submittedQuery, setSubmittedQuery] = useState("");
  const [source, setSource] = useState<ImportSource>("esco");
  const [version, setVersion] = useState("");
  const [releaseDate, setReleaseDate] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const isTaxonomyAdmin = user?.roles.some((role) => role.name === "admin" || role.name === "researcher");

  const versionsQuery = useQuery({
    queryKey: ["taxonomy", "versions"],
    queryFn: () => listTaxonomyVersions(accessToken as string),
    enabled: Boolean(accessToken && isTaxonomyAdmin),
  });
  const mappingsQuery = useQuery({
    queryKey: ["taxonomy", "mappings"],
    queryFn: () => listTaxonomyMappings(accessToken as string),
    enabled: Boolean(accessToken && isTaxonomyAdmin),
  });
  const searchQuery = useQuery({
    queryKey: ["taxonomy", "search", submittedQuery],
    queryFn: () => searchTaxonomy(accessToken as string, submittedQuery),
    enabled: Boolean(accessToken && submittedQuery.length >= 2),
  });

  // Bundled sample data is for local testing only.
  const sampleVersions = new Set((versionsQuery.data ?? []).filter((item) => item.is_sample).map((item) => item.version));
  const releases = (versionsQuery.data ?? []).filter((item) => !item.is_sample);
  const mappings = (mappingsQuery.data ?? []).filter((mapping) => !sampleVersions.has(mapping.version));

  function refreshTaxonomyData() {
    queryClient.invalidateQueries({ queryKey: ["taxonomy"] });
  }

  const importMutation = useMutation({
    mutationFn: () =>
      importTaxonomyRelease(
        accessToken as string,
        source,
        file as File,
        version,
        releaseDate,
      ),
    onSuccess: () => {
      setFile(null);
      refreshTaxonomyData();
    },
  });

  if (user && !isTaxonomyAdmin) {
    return <Navigate to="/dashboard" replace />;
  }

  function submitSearch(event: FormEvent) {
    event.preventDefault();
    setSubmittedQuery(query.trim());
  }

  function submitImport(event: FormEvent) {
    event.preventDefault();
    if (file && version.trim()) {
      importMutation.mutate();
    }
  }

  return (
    <div className="space-y-6">
      <header className="animate-rise">
        <p className="eyebrow">Administration</p>
        <h1 className="mt-1 text-4xl font-semibold tracking-tight text-ink">Taxonomy</h1>
      </header>

      <section className="card animate-rise">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <h2 className="flex items-center gap-2 text-lg font-semibold text-ink">
              Releases
              <Tip label="About releases" align="left">Official ESCO and O*NET imports. Bundled sample data (local testing only) is not shown.</Tip>
            </h2>
          </div>
        </div>

        <form className="mt-5 grid gap-3 border-y border-line py-5 md:grid-cols-5" onSubmit={submitImport}>
          <label className="text-sm font-medium text-ink">
            Dataset
            <select className="field mt-1 w-full" value={source} onChange={(event) => setSource(event.target.value as ImportSource)}>
              <option value="esco">ESCO release</option>
              <option value="onet">O*NET release</option>
              <option value="mappings">ESCO–O*NET mappings</option>
            </select>
          </label>
          <label className="text-sm font-medium text-ink">
            Version
            <input className="field mt-1 w-full" onChange={(event) => setVersion(event.target.value)} placeholder={source === "esco" ? "1.2.1" : source === "onet" ? "29.0 or 31.0" : "Mapping version"} value={version} />
          </label>
          <label className="text-sm font-medium text-ink">
            Release date
            <input className="field mt-1 w-full" disabled={source === "mappings"} onChange={(event) => setReleaseDate(event.target.value)} type="date" value={releaseDate} />
          </label>
          <label className="text-sm font-medium text-ink md:col-span-1">
            Import file
            <input accept={source === "mappings" ? ".json,.csv,.tsv,.txt" : ".zip,.json,.csv,.tsv,.txt"} className="mt-1 block w-full text-sm" onChange={(event) => setFile(event.target.files?.[0] ?? null)} type="file" />
          </label>
          <div className="flex items-end">
            <button className="inline-flex w-full items-center justify-center gap-2 rounded-lg bg-ocean px-3 py-2 text-sm font-medium text-white disabled:opacity-50" disabled={!file || !version.trim() || importMutation.isPending} type="submit">
              <FileUp size={17} aria-hidden="true" /> Import
            </button>
          </div>
        </form>
        {source === "onet" ? <p className="text-xs text-muted">O*NET 29.0 TXT ZIP or 31.0 CSV ZIP</p> : null}
        {importMutation.error ? <p className="mt-3 text-sm text-miss-text">{importMutation.error.message}</p> : null}

        <div className="mt-4 overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-line text-xs uppercase text-muted"><tr><th className="py-2 pr-4">Source</th><th className="py-2 pr-4">Version</th><th className="py-2 pr-4">Release</th><th className="py-2 pr-4">Mode</th><th className="py-2">Status</th></tr></thead>
            <tbody>{releases.map((item) => <tr className="border-b border-line" key={item.id}><td className="py-3 pr-4 font-medium text-ink">{item.source_code}</td><td className="py-3 pr-4">{item.version}</td><td className="py-3 pr-4">{item.release_date || "Not supplied"}</td><td className="py-3 pr-4"><span className={`rounded-lg px-2 py-1 text-xs ${item.is_sample ? "bg-caution-bg text-caution-text" : "bg-teal-soft text-teal-text"}`}>{item.is_sample ? "Sample" : "Official"}</span></td><td className="py-3">{item.status}</td></tr>)}</tbody>
          </table>
          {!versionsQuery.isLoading && releases.length === 0 ? <p className="py-4 text-sm text-muted">No releases</p> : null}
        </div>
      </section>

      <section className="card animate-rise">
        <h2 className="text-lg font-semibold text-ink">Concept search</h2>
        <form className="mt-3 flex max-w-xl gap-2" onSubmit={submitSearch}>
          <input className="min-w-0 flex-1 rounded-lg border border-line px-3 py-2" onChange={(event) => setQuery(event.target.value)} placeholder="Search skills or occupations" value={query} />
          <button className="inline-flex h-10 w-10 items-center justify-center rounded-lg bg-ocean text-white" aria-label="Search taxonomy" type="submit"><Search size={18} aria-hidden="true" /></button>
        </form>
        <div className="mt-4 divide-y divide-line border-y border-line">
          {(searchQuery.data ?? []).map((concept) => <article className="py-4" key={concept.id}><div className="flex flex-wrap items-center gap-2"><h3 className="font-semibold text-ink">{concept.preferred_label}</h3><span className="rounded-lg bg-neutral-bg px-2 py-1 text-xs text-muted">{concept.source_code} {concept.taxonomy_version}</span><span className="text-xs text-muted">{concept.concept_type}</span></div><p className="mt-1 text-sm text-muted">{concept.description || "No description supplied."}</p>{concept.alternative_labels.length ? <p className="mt-2 text-xs text-muted">Also: {concept.alternative_labels.join(", ")}</p> : null}</article>)}
        </div>
      </section>

      {accessToken && isTaxonomyAdmin ? <TaxonomyReviewPanel accessToken={accessToken} /> : null}

      <section className="card animate-rise">
        <h2 className="text-lg font-semibold text-ink">ESCO–O*NET occupation mappings</h2>
        <div className="mt-4 divide-y divide-line border-y border-line">{mappings.map((mapping) => <div className="grid gap-1 py-3 text-sm md:grid-cols-[1fr_auto_1fr] md:items-center" key={mapping.id}><span>{mapping.esco_label}</span><span className="text-muted">maps to</span><span className="font-medium text-ink">{mapping.onet_code} · {mapping.onet_title}</span></div>)}</div>
        {!mappingsQuery.isLoading && mappings.length === 0 ? <p className="py-4 text-sm text-muted">No mappings</p> : null}
      </section>
    </div>
  );
}
