export type ReportItem = {
  id: string;
  text: string;
};

export type DuplicateGroup = {
  report_ids: string[];
  canonical_text: string;
};

export type AnalysisResult = {
  method: string;
  duplicate_groups: DuplicateGroup[];
  unique_count: number;
  duplicate_count: number;
};

export type AnalysisStatus = "pending" | "completed" | "failed";

export type AnalysisRecord = {
  id: string;
  status: AnalysisStatus;
  report_count: number;
  result: AnalysisResult | null;
  created_at: string;
  updated_at: string;
};

export type ApiError = {
  status: number;
  message: string;
};
