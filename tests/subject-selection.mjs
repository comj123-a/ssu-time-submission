import assert from "node:assert/strict";
import {
  subjectCategoryMatches,
  requiredGroupSelected,
} from "../frontend/journey/simple-flow.js";
const catalog = [
  { id: "m", category: "전공필수" },
  { id: "s1", category: "교양필수", requiredGroup: "SW와AI" },
  { id: "s2", category: "교양필수", requiredGroup: "SW와AI" },
  { id: "cte", category: "교양필수", requiredGroup: "CTE" },
  { id: "e", category: "교양선택" },
];
assert.deepEqual(
  catalog.filter((c) => subjectCategoryMatches(c, "major")).map((c) => c.id),
  ["m"],
);
assert.deepEqual(
  catalog.filter((c) => subjectCategoryMatches(c, "required")).map((c) => c.id),
  ["s1", "s2", "cte"],
);
assert.equal(requiredGroupSelected(catalog[2], ["s1"], catalog), true);
assert.equal(requiredGroupSelected(catalog[1], ["s1"], catalog), false);
assert.equal(requiredGroupSelected(catalog[3], ["s1"], catalog), false);
assert.equal(requiredGroupSelected(catalog[4], ["s1"], catalog), false);
console.log(
  "Subject selection: separate major/required tabs and same-group guard passed.",
);
