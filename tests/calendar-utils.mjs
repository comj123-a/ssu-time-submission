import assert from "node:assert/strict";
import { calendarBounds } from "../frontend/journey/calendar-utils.js";
const plan = (end) => ({
  sections: [{ meetings: [{ day: 0, start: 540, end }] }],
});
assert.deepEqual(
  calendarBounds(plan(900)).ticks,
  [9, 10, 11, 12, 13, 14, 15, 16, 17, 18],
);
assert.equal(calendarBounds(plan(1245)).end, 1260);
assert.equal(calendarBounds(plan(1245)).hours, 12);
assert.equal(calendarBounds(plan(1440)).end, 1440);
assert.equal(calendarBounds(plan(1440)).ticks.at(-1), 24);
assert.equal(calendarBounds(plan(1440)).hours, 15);
console.log("Calendar bounds: daytime, evening and midnight boundary passed");
