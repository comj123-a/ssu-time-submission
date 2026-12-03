import { START_MINUTE, END_MINUTE } from "./calendar-utils.js";

export const validEarliest = (value) =>
  Number.isInteger(value) && value >= START_MINUTE && value < END_MINUTE;
export const validBlockedTimes = (slots) =>
  Array.isArray(slots) &&
  slots.length <= 12 &&
  slots.every(
    (s) =>
      s &&
      Object.keys(s).sort().join(",") === "day,end,start" &&
      [s.day, s.start, s.end].every(Number.isInteger) &&
      s.day >= 0 &&
      s.day < 5 &&
      s.start >= START_MINUTE &&
      s.start < s.end &&
      s.end <= END_MINUTE,
  );
export function catalogPins(pins, courseIds, catalog) {
  if (!pins || typeof pins !== "object" || Array.isArray(pins)) return {};
  return Object.fromEntries(
    Object.entries(pins).filter(
      ([cid, sid]) =>
        courseIds.includes(cid) &&
        typeof sid === "string" &&
        catalog.some(
          (c) =>
            c.id === cid &&
            c.eligible &&
            Array.isArray(c.sectionIds) &&
            c.sectionIds.includes(sid),
        ),
    ),
  );
}
export const planMatchesPins = (plan, pins) =>
  Object.entries(pins).every(([cid, sid]) =>
    plan.sections.some((s) => s.courseId === cid && s.id === sid),
  );
export const planMatchesTimes = (plan, slots, earliest) =>
  plan.sections.every((s) =>
    s.meetings.every(
      (m) =>
        m.start >= earliest &&
        !slots.some(
          (b) => b.day === m.day && b.start < m.end && m.start < b.end,
        ),
    ),
  );
export const clock = (minutes) =>
  `${String(Math.floor(minutes / 60)).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;
export function timeOptions(value, end = false) {
  const values = Array.from(
    { length: end ? 61 : 60 },
    (_, i) => START_MINUTE + i * 15,
  );
  if (!values.includes(value)) values.push(value);
  return values
    .sort((a, b) => a - b)
    .map(
      (v) =>
        `<option value="${v}"${v === value ? " selected" : ""}>${clock(v)}</option>`,
    )
    .join("");
}
