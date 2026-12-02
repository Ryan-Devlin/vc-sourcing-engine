export const formatCount = (value) => Number(value || 0).toLocaleString();

/* ------------------------------------------------------------------ time
 * The server stores UTC. Everything shown is Eastern time, whatever the
 * viewer's own clock says, so every page and every teammate sees the same day.
 */
export const EASTERN_TIME_ZONE = "America/New_York";
const CALENDAR_VALUE = /^\d{4}(-\d{2}){0,2}$/;
const NAIVE_TIMESTAMP = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/;
const EASTERN_KEY = new Intl.DateTimeFormat("en-CA", {
  timeZone: EASTERN_TIME_ZONE, year: "numeric", month: "2-digit", day: "2-digit",
});

/** An instant as a Date. A timestamp without a zone is the server's UTC. */
function toInstant(value) {
  if (value instanceof Date) return value;
  const text = String(value ?? "").trim();
  return new Date(NAIVE_TIMESTAMP.test(text) ? `${text.replace(" ", "T")}Z` : text);
}

/** The Eastern calendar date ("2026-12-02") an instant falls on. */
export function easternDateKey(value) {
  const instant = toInstant(value);
  return Number.isNaN(instant.getTime()) ? "" : EASTERN_KEY.format(instant);
}

/** Whole Eastern calendar days from `value` to `now`, or null. */
export function easternDaysAgo(value, now = new Date()) {
  const then = easternDateKey(value);
  const today = easternDateKey(now);
  if (!then || !today) return null;
  return Math.round((Date.parse(`${today}T00:00:00Z`) - Date.parse(`${then}T00:00:00Z`)) / 86400000);
}

/** "Dec 2, 2026". A bare calendar date is shown as written, never shifted. */
export function formatEasternDate(value) {
  if (value === null || value === undefined || value === "") return "—";
  const text = String(value).trim();
  if (CALENDAR_VALUE.test(text)) {
    const [year, month = "01", day = "01"] = text.split("-");
    return new Date(Date.UTC(Number(year), Number(month) - 1, Number(day))).toLocaleDateString("en-US", {
      month: "short", day: "numeric", year: "numeric", timeZone: "UTC",
    });
  }
  const instant = toInstant(text);
  if (Number.isNaN(instant.getTime())) return text.slice(0, 10);
  return instant.toLocaleDateString("en-US", {
    month: "short", day: "numeric", year: "numeric", timeZone: EASTERN_TIME_ZONE,
  });
}

/** "Dec 2, 2026, 3:04 PM ET". */
export function formatEasternDateTime(value) {
  if (value === null || value === undefined || value === "") return "—";
  const text = String(value).trim();
  if (CALENDAR_VALUE.test(text)) return formatEasternDate(text);
  const instant = toInstant(text);
  if (Number.isNaN(instant.getTime())) return text;
  return `${instant.toLocaleString("en-US", {
    month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit",
    timeZone: EASTERN_TIME_ZONE,
  })} ET`;
}

export function pageCount(total, pageSize = 100) {
  return Math.max(1, Math.ceil(Number(total || 0) / pageSize));
}

export function plainSnippet(value) {
  return String(value || "").replace(/<\/?mark>/gi, "");
}

export function dealAgeLabel(value, now = new Date()) {
  const observed = new Date(value);
  if (!value || Number.isNaN(observed.getTime())) return "Age unknown";
  const days = Math.max(0, Math.floor((now.getTime() - observed.getTime()) / 86400000));
  if (days === 0) return "Today";
  return `${days} day${days === 1 ? "" : "s"} old`;
}

/** "Today", "Yesterday", "3 days ago" -- how long ago a record arrived.
 *
 * Dates a record by the first timestamp that means "when we found this",
 * falling back through the ones different tables happen to carry. updated_at
 * is last on purpose: every re-screen refreshes it, so leading with it dates
 * every long-standing record as today.
 */
export function addedAtValue(row) {
  if (!row) return "";
  return (
    row.first_seen ||
    row.classified_at ||
    row.labeled_at ||
    row.detected_at ||
    row.created_at ||
    row.requested_at ||
    row.started_at ||
    row.updated_at ||
    ""
  );
}

export function daysAgoLabel(value, now = new Date()) {
  if (!value) return "—";
  // Eastern calendar days, not elapsed 24-hour periods: something added at
  // 11pm yesterday reads "Yesterday" this morning rather than "Today", which
  // is what anyone comparing the column against a date expects.
  const days = easternDaysAgo(value, now);
  if (days === null) return "—";
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  return `${days} days ago`;
}
