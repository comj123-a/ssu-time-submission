import assert from "node:assert/strict";
import { scoreExplanationHTML } from "../frontend/journey/score-explanation.js";
assert.equal(scoreExplanationHTML({}), "");
const plan = {
  scoreBreakdown: {
    total: 66,
    requestedPriority: "taste",
    appliedPriority: "balanced",
    evidenceCoverage: 25,
    notice: "<script>unsafe</script>",
    components: [
      { label: "<img src=x>", value: 50, weight: 45, contribution: 22.5 },
    ],
  },
};
const html = scoreExplanationHTML(plan);
assert.ok(html.includes("45%"));
assert.ok(html.includes("22.50"));
assert.ok(html.includes("균형형 비중"));
assert.ok(html.includes("&lt;img"));
assert.ok(!html.includes("unsafe"));
assert.ok(!html.includes("<script>"));
assert.ok(!html.includes("<img"));
for (const value of [NaN, Infinity, -1, 101]) {
  const invalid = structuredClone(plan);
  invalid.scoreBreakdown.components[0].value = value;
  assert.equal(scoreExplanationHTML(invalid), "");
}
console.log(
  "Score explanation: measured weights, fallback, escaping and invalid values passed.",
);
const noTaste = structuredClone(plan);
noTaste.scoreBreakdown.evidenceCoverage = null;
assert(scoreExplanationHTML(noTaste).includes("취향 미선택"));
assert(!scoreExplanationHTML(noTaste).includes("근거 확인 비율 %"));
