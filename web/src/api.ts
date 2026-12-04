import type { AnalysisRecord, ApiError, ReportItem } from "./types";

const ANALYSES_URL = "/api/v1/analyses";

function formatDetail(detail: unknown): string {
  if (typeof detail === "string") {
    return detail;
  }
  if (Array.isArray(detail)) {
    return detail
      .map((item) => {
        if (typeof item === "object" && item !== null && "msg" in item) {
          return String((item as { msg: unknown }).msg);
        }
        return JSON.stringify(item);
      })
      .join("; ");
  }
  if (detail && typeof detail === "object") {
    return JSON.stringify(detail);
  }
  return "Request failed";
}

export async function createAnalysis(
  reports: ReportItem[],
): Promise<AnalysisRecord> {
  let response: Response;
  try {
    response = await fetch(ANALYSES_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reports }),
    });
  } catch {
    const error: ApiError = {
      status: 0,
      message: "Could not reach the API. Check that the gateway is running.",
    };
    throw error;
  }

  if (!response.ok) {
    let message = `Request failed (${response.status})`;
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (body.detail !== undefined) {
        message = formatDetail(body.detail);
      }
    } catch {
      // keep status-based message
    }

    if (response.status === 503) {
      message = "Analysis unavailable (quota or upstream limit). Try again later.";
    } else if (response.status === 504) {
      message = "Analysis timed out. Try fewer reports or try again.";
    } else if (response.status === 502) {
      message = "Analysis service returned an unexpected response.";
    }

    const error: ApiError = { status: response.status, message };
    throw error;
  }

  return (await response.json()) as AnalysisRecord;
}
