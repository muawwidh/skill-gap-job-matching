/** Months are "YYYY-MM"; a null end month means "present". */
export type Occupation = { concept_id: string; label: string; isco_code: string | null; isco_unit_group: string };
/** method: "label" matched by wording, "embedding" by similar meaning. */
export type OccupationSuggestion = Occupation & { confidence: number; method?: "label" | "embedding" };

export type WorkEntry = {
  id: string;
  title: string;
  start_month: string;
  end_month: string | null;
  source: "manual" | "cv_detected";
  /** null for manual entries. */
  source_cv_id: string | null;
  /** false for entries taken from a CV that is not active. */
  used_for_matching: boolean;
  months: number;
  occupation: Occupation | null;
};

export type WorkEntryPayload = {
  title: string;
  start_month: string;
  end_month: string | null;
  occupation_concept_id: string | null;
  source: "manual" | "cv_detected";
  source_cv_id?: string | null;
};

export type DetectedWorkEntry = {
  title: string;
  /** Offered when the title is uncertain. */
  title_choices?: string[];
  cv_id: string;
  start_month: string;
  end_month: string | null;
  month_precision: boolean;
};
