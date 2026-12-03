import assert from "node:assert/strict";
import {
  validBlockedTimes,
  validEarliest,
  catalogPins,
  planMatchesPins,
  planMatchesTimes,
  timeOptions,
} from "../frontend/journey/personal-constraints.js";
assert(validBlockedTimes([]));
assert(validBlockedTimes([{ day: 4, start: 1380, end: 1440 }]));
for (const slots of [
  null,
  {},
  [{}],
  [{ day: 5, start: 600, end: 700 }],
  [{ day: 0, start: 600, end: 600 }],
  [{ day: 0, start: 600, end: 700, note: "no" }],
  Array(13).fill({ day: 0, start: 600, end: 700 }),
])
  assert(!validBlockedTimes(slots));
for (const start of [540, 630, 1439]) assert(validEarliest(start));
for (const start of [null, true, "540", 539, 1440])
  assert(!validEarliest(start));
const catalog = [
  { id: "one", eligible: true, sectionIds: ["s1"] },
  { id: "two", eligible: false, sectionIds: ["s2"] },
];
assert.deepEqual(
  catalogPins({ one: "s1", two: "s2", other: "s3" }, ["one", "two"], catalog),
  { one: "s1" },
);
assert.deepEqual(catalogPins({ one: "old" }, ["one"], catalog), {});
assert.deepEqual(catalogPins({ one: "s1" }, [], catalog), {});
const plan = {
  sections: [
    { id: "s1", courseId: "one", meetings: [{ day: 0, start: 630, end: 720 }] },
  ],
};
assert(planMatchesPins(plan, { one: "s1" }));
assert(!planMatchesPins(plan, { one: "other" }));
assert(planMatchesTimes(plan, [{ day: 0, start: 720, end: 810 }], 630));
assert(!planMatchesTimes(plan, [{ day: 0, start: 719, end: 810 }], 630));
assert(!planMatchesTimes(plan, [], 631));
assert(timeOptions(1440, true).includes("24:00"));
assert(timeOptions(667).includes('value="667" selected'));
console.log(
  "Personal constraints: strict validation, locks, boundary overlap, saved minute options passed.",
);
