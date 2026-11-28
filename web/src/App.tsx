import { useMemo, useRef, useState } from "react";
import { createAnalysis } from "./api";
import {
  guessIdColumn,
  guessTextColumn,
  parseCsvFile,
  reportsFromBulkText,
  reportsFromColumn,
  type ReportPreview,
} from "./csv";
import { MAX_REPORTS, MAX_TEXT_LENGTH, MIN_REPORTS } from "./limits";
import { SAMPLE_REPORTS } from "./sampleData";
import type { AnalysisRecord, ApiError, ReportItem } from "./types";

type InputMode = "text" | "csv";

function unmatchedReports(
  submitted: ReportItem[],
  record: AnalysisRecord,
): ReportItem[] {
  const grouped = new Set(
    (record.result?.duplicate_groups ?? []).flatMap((g) => g.report_ids),
  );
  return submitted.filter((report) => !grouped.has(report.id));
}

function sampleBulkText(): string {
  return SAMPLE_REPORTS.map((report) => report.text).join("\n");
}

export default function App() {
  const fileInputRef = useRef<HTMLInputElement>(null);

  const [mode, setMode] = useState<InputMode>("text");
  const [bulkText, setBulkText] = useState(sampleBulkText);
  const [csvRows, setCsvRows] = useState<Record<string, string>[]>([]);
  const [csvColumns, setCsvColumns] = useState<string[]>([]);
  const [textColumn, setTextColumn] = useState("");
  const [idColumn, setIdColumn] = useState<string>("");
  const [csvFileName, setCsvFileName] = useState<string | null>(null);
  const [csvError, setCsvError] = useState<string | null>(null);

  const [submitted, setSubmitted] = useState<ReportItem[] | null>(null);
  const [record, setRecord] = useState<AnalysisRecord | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const preview: ReportPreview = useMemo(() => {
    if (mode === "text") {
      return reportsFromBulkText(bulkText);
    }
    if (!textColumn || csvRows.length === 0) {
      return {
        reports: [],
        totalRows: csvRows.length,
        emptySkipped: 0,
        overlongCount: 0,
        truncatedToMax: false,
        issues: csvRows.length === 0
          ? ["Import a CSV to continue."]
          : ["Select a text column."],
        valid: false,
      };
    }
    return reportsFromColumn(
      csvRows,
      textColumn,
      idColumn.trim() ? idColumn : null,
    );
  }, [mode, bulkText, csvRows, textColumn, idColumn]);

  async function onCsvSelected(file: File | undefined) {
    if (!file) {
      return;
    }
    setCsvError(null);
    setError(null);
    setRecord(null);
    setSubmitted(null);

    const parsed = await parseCsvFile(file);
    if (parsed.error) {
      setCsvRows([]);
      setCsvColumns([]);
      setTextColumn("");
      setIdColumn("");
      setCsvFileName(null);
      setCsvError(parsed.error);
      return;
    }

    const nextText = guessTextColumn(parsed.columns);
    const nextId = guessIdColumn(parsed.columns, nextText);
    setCsvRows(parsed.rows);
    setCsvColumns(parsed.columns);
    setTextColumn(nextText);
    setIdColumn(nextId ?? "");
    setCsvFileName(file.name);
  }

  function loadSampleText() {
    setMode("text");
    setBulkText(sampleBulkText());
    setError(null);
    setRecord(null);
    setSubmitted(null);
  }

  function clearInput() {
    setBulkText("");
    setCsvRows([]);
    setCsvColumns([]);
    setTextColumn("");
    setIdColumn("");
    setCsvFileName(null);
    setCsvError(null);
    setError(null);
    setRecord(null);
    setSubmitted(null);
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
  }

  async function onSubmit() {
    if (!preview.valid) {
      setError(preview.issues[0] ?? "Fix validation issues before running.");
      return;
    }

    setLoading(true);
    setError(null);
    setRecord(null);
    setSubmitted(preview.reports);

    try {
      const result = await createAnalysis(preview.reports);
      setRecord(result);
    } catch (err) {
      const apiError = err as ApiError;
      setError(apiError.message || "Analysis failed.");
    } finally {
      setLoading(false);
    }
  }

  const unmatched =
    submitted && record?.result ? unmatchedReports(submitted, record) : [];

  return (
    <main className="app">
      <header className="topbar">
        <div className="brand">
          <h1>SignalMerge</h1>
          <p>Duplicate report detection</p>
        </div>
        <p className="notice" role="note">
          Do not submit passwords, tokens, or personal data.
        </p>
      </header>

      <div className="workspace">
        <section className="panel input-panel" aria-labelledby="input-heading">
          <div className="panel-header">
            <h2 id="input-heading">Input</h2>
            <div className="mode-tabs" role="tablist" aria-label="Input mode">
              <button
                type="button"
                role="tab"
                aria-selected={mode === "text"}
                className={mode === "text" ? "tab active" : "tab"}
                onClick={() => setMode("text")}
              >
                Bulk text
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={mode === "csv"}
                className={mode === "csv" ? "tab active" : "tab"}
                onClick={() => setMode("csv")}
              >
                CSV
              </button>
            </div>
          </div>

          {mode === "text" ? (
            <div className="input-body">
              <label className="field-label" htmlFor="bulk-text">
                One report per line
              </label>
              <textarea
                id="bulk-text"
                className="bulk-text"
                value={bulkText}
                onChange={(event) => setBulkText(event.target.value)}
                placeholder={"Payment server is down\nCannot reset password"}
                spellCheck
              />
            </div>
          ) : (
            <div className="input-body">
              <div className="csv-toolbar">
                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".csv,text/csv"
                  className="visually-hidden"
                  id="csv-file"
                  onChange={(event) => {
                    void onCsvSelected(event.target.files?.[0]);
                  }}
                />
                <label htmlFor="csv-file" className="btn btn-secondary file-btn">
                  Choose CSV
                </label>
                <a className="btn btn-ghost" href="/sample-reports.csv" download>
                  Sample CSV
                </a>
                {csvFileName && <span className="file-name">{csvFileName}</span>}
              </div>

              {csvError && (
                <div className="status-box error" role="alert">
                  {csvError}
                </div>
              )}

              {csvColumns.length > 0 && (
                <div className="column-pickers">
                  <label>
                    Text column
                    <select
                      value={textColumn}
                      onChange={(event) => setTextColumn(event.target.value)}
                    >
                      {csvColumns.map((column) => (
                        <option key={column} value={column}>
                          {column}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    ID column
                    <select
                      value={idColumn}
                      onChange={(event) => setIdColumn(event.target.value)}
                    >
                      <option value="">Auto (r1, r2, …)</option>
                      {csvColumns
                        .filter((column) => column !== textColumn)
                        .map((column) => (
                          <option key={column} value={column}>
                            {column}
                          </option>
                        ))}
                    </select>
                  </label>
                </div>
              )}
            </div>
          )}

          <div className="preview-bar">
            <div className="preview-stats">
              <strong>{preview.reports.length}</strong>
              <span>
                / {MAX_REPORTS} reports · {MIN_REPORTS} min · {MAX_TEXT_LENGTH}{" "}
                char max
              </span>
            </div>
            {preview.issues.length > 0 && (
              <ul className="preview-issues">
                {preview.issues.map((issue) => (
                  <li key={issue}>{issue}</li>
                ))}
              </ul>
            )}
            {preview.valid && preview.emptySkipped > 0 && (
              <p className="preview-note">
                Skipped {preview.emptySkipped} empty row
                {preview.emptySkipped === 1 ? "" : "s"}.
              </p>
            )}
          </div>

          <div className="actions">
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => void onSubmit()}
              disabled={loading || !preview.valid}
            >
              {loading ? "Analyzing…" : "Run analysis"}
            </button>
            <button type="button" className="btn btn-secondary" onClick={loadSampleText}>
              Sample text
            </button>
            <button type="button" className="btn btn-ghost" onClick={clearInput}>
              Clear
            </button>
          </div>
        </section>

        <section className="panel results-panel" aria-labelledby="results-heading">
          <div className="panel-header">
            <h2 id="results-heading">Results</h2>
            {record?.result && (
              <p>
                {record.result.method} · {record.id.slice(0, 8)}…
              </p>
            )}
          </div>

          {loading && (
            <div className="status-box loading" role="status">
              Running embedding analysis…
            </div>
          )}

          {error && (
            <div className="status-box error" role="alert">
              {error}
            </div>
          )}

          {!loading && !error && !record?.result && (
            <p className="empty-hint">
              Run analysis to see duplicate groups and unmatched reports.
            </p>
          )}

          {record?.result && !loading && (
            <div className="results-body">
              <div className="summary">
                <div>
                  <strong>{record.result.duplicate_groups.length}</strong>
                  <span>groups</span>
                </div>
                <div>
                  <strong>{record.result.duplicate_count}</strong>
                  <span>in groups</span>
                </div>
                <div>
                  <strong>{unmatched.length}</strong>
                  <span>unmatched</span>
                </div>
                <div>
                  <strong>{record.result.unique_count}</strong>
                  <span>clusters</span>
                </div>
              </div>

              <div className="results-split">
                <div className="results-col">
                  <h3 className="section-label">Duplicate groups</h3>
                  {record.result.duplicate_groups.length === 0 ? (
                    <p className="empty-hint">None found.</p>
                  ) : (
                    <div className="group-list">
                      {record.result.duplicate_groups.map((group, index) => (
                        <article
                          className="group"
                          key={`${group.report_ids.join("-")}-${index}`}
                        >
                          <h3>Group {index + 1}</h3>
                          <p className="ids">{group.report_ids.join(" · ")}</p>
                          <p>{group.canonical_text}</p>
                        </article>
                      ))}
                    </div>
                  )}
                </div>

                <div className="results-col">
                  <h3 className="section-label">Unmatched</h3>
                  {unmatched.length === 0 ? (
                    <p className="empty-hint">None.</p>
                  ) : (
                    <ul className="unmatched-list">
                      {unmatched.map((report) => (
                        <li key={report.id}>
                          <strong>{report.id}</strong>
                          <div>{report.text}</div>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </div>
            </div>
          )}
        </section>
      </div>
    </main>
  );
}
