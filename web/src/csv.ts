import Papa from "papaparse";
import { MAX_REPORTS, MAX_TEXT_LENGTH, MIN_REPORTS } from "./limits";
import type { ReportItem } from "./types";

export type CsvParseResult = {
  columns: string[];
  rows: Record<string, string>[];
  error: string | null;
};

export type ReportPreview = {
  reports: ReportItem[];
  totalRows: number;
  emptySkipped: number;
  overlongCount: number;
  truncatedToMax: boolean;
  issues: string[];
  valid: boolean;
};

function cellValue(row: Record<string, string>, column: string): string {
  const raw = row[column];
  return typeof raw === "string" ? raw.trim() : "";
}

export function parseCsvText(text: string): CsvParseResult {
  const parsed = Papa.parse<Record<string, string>>(text, {
    header: true,
    skipEmptyLines: "greedy",
    transformHeader: (header) => header.trim(),
  });

  if (parsed.errors.length > 0 && (!parsed.data || parsed.data.length === 0)) {
    const first = parsed.errors[0];
    return {
      columns: [],
      rows: [],
      error: first?.message ?? "Could not parse CSV.",
    };
  }

  const columns = (parsed.meta.fields ?? []).filter((name) => name.length > 0);
  if (columns.length === 0) {
    return { columns: [], rows: [], error: "CSV has no header columns." };
  }

  const rows = parsed.data.filter((row) =>
    columns.some((column) => cellValue(row, column).length > 0),
  );

  return { columns, rows, error: null };
}

export function parseCsvFile(file: File): Promise<CsvParseResult> {
  return new Promise((resolve) => {
    Papa.parse<Record<string, string>>(file, {
      header: true,
      skipEmptyLines: "greedy",
      transformHeader: (header) => header.trim(),
      complete: (parsed) => {
        if (
          parsed.errors.length > 0 &&
          (!parsed.data || parsed.data.length === 0)
        ) {
          const first = parsed.errors[0];
          resolve({
            columns: [],
            rows: [],
            error: first?.message ?? "Could not parse CSV.",
          });
          return;
        }

        const columns = (parsed.meta.fields ?? []).filter(
          (name) => name.length > 0,
        );
        if (columns.length === 0) {
          resolve({
            columns: [],
            rows: [],
            error: "CSV has no header columns.",
          });
          return;
        }

        const rows = parsed.data.filter((row) =>
          columns.some((column) => cellValue(row, column).length > 0),
        );
        resolve({ columns, rows, error: null });
      },
      error: (err) => {
        resolve({ columns: [], rows: [], error: err.message });
      },
    });
  });
}

export function reportsFromColumn(
  rows: Record<string, string>[],
  column: string,
  idColumn: string | null,
): ReportPreview {
  const issues: string[] = [];
  let emptySkipped = 0;
  let overlongCount = 0;
  const collected: ReportItem[] = [];

  for (let index = 0; index < rows.length; index += 1) {
    const text = cellValue(rows[index], column);
    if (!text) {
      emptySkipped += 1;
      continue;
    }

    if (text.length > MAX_TEXT_LENGTH) {
      overlongCount += 1;
    }

    const rawId = idColumn ? cellValue(rows[index], idColumn) : "";
    const id = rawId || `r${collected.length + 1}`;
    collected.push({ id, text });
  }

  const truncatedToMax = collected.length > MAX_REPORTS;
  const reports = truncatedToMax
    ? collected.slice(0, MAX_REPORTS)
    : collected;

  if (overlongCount > 0) {
    issues.push(
      `${overlongCount} report${overlongCount === 1 ? "" : "s"} exceed ${MAX_TEXT_LENGTH} characters.`,
    );
  }
  if (truncatedToMax) {
    issues.push(
      `CSV has ${collected.length} reports; only the first ${MAX_REPORTS} will be sent.`,
    );
  }
  if (reports.length < MIN_REPORTS) {
    issues.push(`Need at least ${MIN_REPORTS} non-empty reports.`);
  }

  return {
    reports,
    totalRows: rows.length,
    emptySkipped,
    overlongCount,
    truncatedToMax,
    issues,
    valid:
      reports.length >= MIN_REPORTS &&
      reports.length <= MAX_REPORTS &&
      overlongCount === 0,
  };
}

export function reportsFromBulkText(text: string): ReportPreview {
  const lines = text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0);

  let overlongCount = 0;
  const collected: ReportItem[] = lines.map((line, index) => {
    if (line.length > MAX_TEXT_LENGTH) {
      overlongCount += 1;
    }
    return { id: `r${index + 1}`, text: line };
  });

  const truncatedToMax = collected.length > MAX_REPORTS;
  const reports = truncatedToMax
    ? collected.slice(0, MAX_REPORTS)
    : collected;
  const issues: string[] = [];

  if (overlongCount > 0) {
    issues.push(
      `${overlongCount} line${overlongCount === 1 ? "" : "s"} exceed ${MAX_TEXT_LENGTH} characters.`,
    );
  }
  if (truncatedToMax) {
    issues.push(
      `${collected.length} lines found; only the first ${MAX_REPORTS} will be sent.`,
    );
  }
  if (reports.length < MIN_REPORTS) {
    issues.push(`Need at least ${MIN_REPORTS} non-empty lines.`);
  }

  return {
    reports,
    totalRows: lines.length,
    emptySkipped: 0,
    overlongCount,
    truncatedToMax,
    issues,
    valid:
      reports.length >= MIN_REPORTS &&
      reports.length <= MAX_REPORTS &&
      overlongCount === 0,
  };
}

export function guessTextColumn(columns: string[]): string {
  const preferred = ["report_text", "text", "report", "description", "body", "message"];
  const lower = columns.map((c) => c.toLowerCase());
  for (const name of preferred) {
    const index = lower.indexOf(name);
    if (index >= 0) {
      return columns[index];
    }
  }
  return columns[0] ?? "";
}

export function guessIdColumn(columns: string[], textColumn: string): string | null {
  const preferred = ["id", "report_id", "ticket_id"];
  const lower = columns.map((c) => c.toLowerCase());
  for (const name of preferred) {
    const index = lower.indexOf(name);
    if (index >= 0 && columns[index] !== textColumn) {
      return columns[index];
    }
  }
  return null;
}
