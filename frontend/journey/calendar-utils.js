// Weekdays only. Expand the visible range only when a chosen class needs it.
export const START_MINUTE = 9 * 60;
export const END_MINUTE = 24 * 60;

export function calendarBounds(plan) {
  const latest = Math.max(
    18 * 60,
    ...plan.sections.flatMap((s) => s.meetings.map((m) => m.end)),
  );
  const end = Math.min(END_MINUTE, Math.ceil(latest / 60) * 60);
  const span = end - START_MINUTE;
  return {
    start: START_MINUTE,
    end,
    span,
    hours: span / 60,
    ticks: Array.from({ length: span / 60 + 1 }, (_, i) => 9 + i),
  };
}
