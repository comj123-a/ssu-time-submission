import assert from "node:assert/strict";
import {
  checkRecoveryRequest,
  checkReplacement,
  checkActionResult,
  stable,
} from "../frontend/journey/journey-actions.js";
const copy = structuredClone;
const req = {
  courseIds: ["major"],
  pins: { major: "m" },
  goalCredits: 6,
  distribution: "any",
  analyzer: "rules",
  preferences: {
    hardFreeDays: [0],
    preferredFreeDays: [0],
    earliestStart: 630,
    blockedTimes: [{ day: 1, start: 630, end: 720 }],
    targets: { assignment: 0 },
  },
  general: {
    autoAdd: true,
    keywords: "예술",
    priorityCategory: "any",
    excludedCourseIds: [],
  },
};
const recovery = copy(req);
recovery.preferences.hardFreeDays = [];
assert(checkRecoveryRequest(req, recovery));
for (const mutate of [
  (r) => r.courseIds.pop(),
  (r) => r.goalCredits++,
  (r) => (r.preferences.targets.assignment = 1),
  (r) => (r.preferences.preferredFreeDays = []),
  (r) => (r.pins.major = "other"),
  (r) => (r.preferences.hardFreeDays = [4]),
  (r) => (r.preferences.earliestStart = 700),
  (r) => r.preferences.blockedTimes.push({ day: 2, start: 630, end: 720 }),
  (r) => (r.general.autoAdd = false),
]) {
  const bad = copy(recovery);
  mutate(bad);
  assert.throws(() => checkRecoveryRequest(req, bad));
}
assert.throws(() => checkRecoveryRequest(req, req));
const section = (id, cid, day) => ({
  id,
  courseId: cid,
  professor: "가상 교수",
  credits: 3,
  matches: [],
  meetings: [{ day, start: 720, end: 810 }],
});
const old = {
  id: "e|m",
  sections: [section("m", "major", 2), section("e", "elective", 3)],
  credits: 6,
  addedCourseIds: ["elective"],
};
const next = {
  id: "m|n",
  sections: [section("m", "major", 2), section("n", "new", 4)],
  credits: 6,
  addedCourseIds: ["new"],
};
const replacement = copy(req);
replacement.general.excludedCourseIds = ["elective"];
assert(checkReplacement(req, replacement, old, next, "elective"));
for (const mutate of [
  (p) => p.credits--,
  (p) => (p.sections[0].professor = "changed"),
  (p) => (p.sections[0].meetings[0].day = 0),
  (p) => (p.sections[0].id = "other"),
  (p) => (p.sections[1].credits = 2),
  (p) => (p.sections[1].courseId = "elective"),
  (p) => p.sections.pop(),
]) {
  const bad = copy(next);
  mutate(bad);
  assert.throws(() => checkReplacement(req, replacement, old, bad, "elective"));
}
const changed = copy(replacement);
changed.pins = {};
assert.throws(() => checkReplacement(req, changed, old, next, "elective"));
const bootstrap = {
  mode: "sample",
  dataVersion: "v1",
  catalog: [
    ["major", "m"],
    ["elective", "e"],
    ["new", "n"],
  ].map(([id, s]) => ({
    id,
    sectionIds: [s],
    eligible: true,
    credits: 3,
    category: id === "major" ? "전공선택" : "교양선택",
  })),
};
const answer = {
  plans: [next],
  meta: {
    dataVersion: "v1",
    sample: true,
    academicConnected: false,
    status: "complete",
  },
};
assert(checkActionResult(answer, replacement, bootstrap));
const requiredInAutoPool = copy(bootstrap);
requiredInAutoPool.catalog.find((c) => c.id === "new").category = "교양필수";
assert.throws(() => checkActionResult(answer, replacement, requiredInAutoPool));
const withFields = copy(replacement);
withFields.general.fields = ["과학"];
const fieldCatalog = copy(bootstrap);
fieldCatalog.catalog.find((c) => c.id === "new").generalFields = ["예술"];
assert.throws(() => checkActionResult(answer, withFields, fieldCatalog));
fieldCatalog.catalog.find((c) => c.id === "new").generalFields = ["과학"];
assert(checkActionResult(answer, withFields, fieldCatalog));
fieldCatalog.catalog.find((c) => c.id === "new").automaticSectionIds = [];
assert.throws(() => checkActionResult(answer, withFields, fieldCatalog));
for (const mutate of [
  (a) => (a.meta.dataVersion = "stale"),
  (a) => (a.meta.sample = false),
  (a) => (a.meta.status = "infeasible"),
  (a) => (a.plans[0].id = "forged"),
  (a) => (a.plans[0].sections[1].id = "unknown"),
  (a) => (a.plans[0].sections[1].credits = 2),
  (a) => (a.plans[0].sections[1].meetings[0].day = 0),
  (a) => (a.plans[0].sections[1].meetings[0].day = 2),
  (a) => (a.plans[0].sections[0].meetings[0].start = 600),
  (a) => (a.plans[0].addedCourseIds = null),
]) {
  const bad = copy(answer);
  mutate(bad);
  assert.throws(() => checkActionResult(bad, replacement, bootstrap));
}
assert.equal(stable({ b: 1, a: 2 }), stable({ a: 2, b: 1 }));
console.log(
  "Journey actions: explicit-change boundaries, fixed-section swaps and action-result validation passed.",
);
