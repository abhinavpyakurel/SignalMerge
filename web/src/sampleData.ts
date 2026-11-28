import type { ReportItem } from "./types";

/** Demo reports with intentional near-duplicates for a quick end-to-end check. */
export const SAMPLE_REPORTS: ReportItem[] = [
  {
    id: "r1",
    text: "The payment server is down and customers cannot check out.",
  },
  {
    id: "r2",
    text: "Payment server outage right now — checkout is failing for everyone.",
  },
  {
    id: "r3",
    text: "I cannot reset my password; the reset email never arrives.",
  },
  {
    id: "r4",
    text: "Password reset emails are not being delivered to users.",
  },
  {
    id: "r5",
    text: "The mobile app crashes when opening the order history screen.",
  },
];
