import assert from "node:assert/strict";
import { creditLimitNote } from "../frontend/journey/credit-limit.js";
assert.match(creditLimitNote(), /미확인/);
assert.match(
  creditLimitNote({ kind: "user-confirmed-school", cap: 19 }),
  /직접 확인한 한도 19/,
);
const html = creditLimitNote({
  kind: "calculated-school-rules",
  cap: 25,
  reasons: ["기본 19", "<img src=x onerror=alert(1)>"],
  caveat: "<script>bad</script>",
  gpa: 4.25,
});
assert.match(html, /25학점/);
assert.match(html, /학교 확정값 아님/);
assert.match(html, /<details/);
assert.ok(!html.includes("<img"));
assert.ok(!html.includes("<script>"));
assert.ok(!html.includes("4.25"));
console.log("Credit cap rendering/escape/source distinction checks passed");
