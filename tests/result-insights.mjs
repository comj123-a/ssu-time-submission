import assert from "node:assert/strict";
import {
  planComparisonHTML,
  planCreditSummaryHTML,
  generalReasonHTML,
  planEvidenceHTML,
  changedSections,
  tasteDeltaHTML,
  evidenceChainHTML,
  validComparisonMetrics,
} from "../frontend/journey/result-insights.js";
const section = {
  id: "a",
  courseId: "c",
  courseName: "<img src=x>",
  professor: "가상 A",
  division: "01",
  meetings: [{ day: 0, start: 600, end: 675 }],
  matches: [{ actual: 0.15 }],
};
const before = {
  sections: [section],
  credits: 3,
  score: 70,
  title: "균형형",
  metrics: {
    days: 1,
    freeDays: [1, 2, 3, 4],
    earliestStart: 600,
    latestEnd: 675,
    gapMinutes: 0,
    observedFit: 25,
    evidenceCoverage: 100,
  },
};
const after = structuredClone(before);
after.sections[0] = { ...section, id: "b", professor: "가상 B" };
after.metrics.observedFit = 95;
assert.equal(changedSections(before, after)[0].kind, "changed");
const reordered = structuredClone(before);
reordered.sections[0].meetings.reverse();
assert.equal(changedSections(before, reordered).length, 0);
const comparison = planComparisonHTML([before, after], 1);
assert(comparison.includes('aria-pressed="true"'));
assert(comparison.includes("B안 보기"));
assert(comparison.includes("10:00"));
assert(comparison.includes("직접 선택 과목의 강의평 근거"));
assert(comparison.includes("1/1과목"));
assert(!comparison.includes("100%"));
assert(!comparison.includes("undefined"));
const baseCredits = { ...before, credits: 17 };
const options = [
  [
    ["아웃도어스포츠", 1],
    ["독일지역학입문", 2],
  ],
  [["공연예술의이해", 3]],
  [["일본영상예술과문학", 3]],
].map((courses) => {
  const electives = courses.map(([courseName, credits]) => ({
    courseId: courseName,
    courseName,
    credits,
  }));
  return {
    ...baseCredits,
    credits: 20,
    sections: [...baseCredits.sections, ...electives],
    addedCourseIds: electives.map((course) => course.courseId),
  };
});
for (const [index, plan] of options.entries()) {
  const summary = planCreditSummaryHTML(plan);
  assert.match(summary, /20학점.*직접 선택 17학점 \+ 자동 교양 3학점/);
  assert(summary.includes(plan.addedCourseIds[0]));
  assert(
    !summary.includes(options[(index + 1) % options.length].addedCourseIds[0]),
  );
}
assert.match(planCreditSummaryHTML(baseCredits), /17학점.*자동 교양 0학점/);
assert(!planCreditSummaryHTML(baseCredits).includes("자동 추가 ·"));
assert.match(planComparisonHTML(options, 2), /일본영상예술과문학 3학점/);
const field = "[‘23이후]문화·예술";
const artElective = {
  sections: [{ courseId: "art", credits: 3, generalFields: [field] }],
  generalReasons: [
    { courseId: "art", courseName: "예술과미학", keywordMatch: 57 },
  ],
};
assert.match(
  generalReasonHTML(artElective, [field]),
  /선택한 관심 분야 · 문화·예술/,
);
assert.match(generalReasonHTML(artElective, [field]), /예술과미학 3학점/);
assert.doesNotMatch(
  generalReasonHTML(artElective, ["스포츠"]),
  /선택한 관심 분야/,
);
const delta = tasteDeltaHTML(
  { beforeReevaluated: before, label: "팀플", changeLabel: "적음 · ★" },
  after,
);
assert(delta.includes("+70점"));
assert(delta.includes("변경 후 취향"));
assert(delta.includes("&lt;img"));
assert(!delta.includes("<img"));
assert(
  tasteDeltaHTML({ beforeReevaluated: before }, before).includes(
    "구성은 같아요",
  ),
);
const unknown = structuredClone(before);
unknown.metrics.observedFit = null;
assert(
  tasteDeltaHTML({ beforeReevaluated: unknown }, after).includes(
    "차이를 계산하지 않았어요",
  ),
);
const source = {
  feature: "assignment",
  actual: 0.1,
  wanted: 0.15,
  items: [
    { quote: "<script>원문</script>", reviewId: "r", relation: "aligned" },
  ],
};
const chain = evidenceChainHTML(
  source,
  { fit: 95, importance: 3 },
  "analysis-source-quotes",
);
assert(chain.includes("규칙 분석"));
assert(chain.includes("적합도 95점"));
assert(chain.includes("★ 중요"));
assert(chain.includes("&lt;script&gt;"));
assert(!chain.includes("<script>"));
assert(!chain.includes("직접 검수"));
assert(
  evidenceChainHTML(
    { ...source, reviewStatus: "manual" },
    { fit: 95 },
    "reviewed-source-quotes",
  ).includes("직접 검수"),
);
assert(
  evidenceChainHTML({ ...source, actual: null }, { fit: 50 }, "x").includes(
    "확인된 적합도 없음",
  ),
);
assert(
  !evidenceChainHTML({ ...source, actual: null }, { fit: 50 }, "x").includes(
    "적합도 50점",
  ),
);
console.log(
  "Result insights: same-condition comparison, unchanged/missing evidence, safe excerpts and source distinction passed.",
);
const partial = structuredClone(before);
partial.metrics.evidenceCoverage = 38;
partial.sections[0].evidenceCount = 2;
partial.sections[0].reviewProfile = {
  featureProfiles: { exam: { status: "mixed" } },
};
partial.sections[0].matches = [
  {
    feature: "exam",
    label: "시험 부담",
    wanted: 0.15,
    importance: 3,
    actual: null,
    fit: 50,
    support: 0,
  },
  {
    feature: "assignment",
    label: "과제량",
    wanted: 0.15,
    importance: 1,
    actual: 0.1,
    fit: 95,
  },
  {
    feature: "grading",
    label: "학점 부여",
    wanted: 0.85,
    importance: 1,
    actual: null,
    fit: 50,
    support: 0,
  },
];
const partialEvidence = planEvidenceHTML(partial);
assert(partialEvidence.includes("선택 항목의 근거 확인 38%"));
assert(planComparisonHTML([partial], 0).includes("1/1과목"));
assert(!planComparisonHTML([partial], 0).includes("38%"));
const withElective = {
  ...partial,
  addedCourseIds: ["auto"],
  sections: [
    ...partial.sections,
    {
      id: "auto-section",
      courseId: "auto",
      courseName: "음악과삶의융합",
      credits: 2,
      generalFields: [field],
      evidenceCount: 0,
      matches: [{ actual: null }],
    },
  ],
};
assert(planComparisonHTML([withElective], 0).includes("1/1과목"));
const electiveEvidence = planEvidenceHTML(withElective, [field]);
assert.match(electiveEvidence, /전체 강의평 근거 반영 1\/2과목/);
assert.match(electiveEvidence, /자동 추가 교양의 추천 이유/);
assert.match(electiveEvidence, /음악과삶의융합 2학점/);
assert.match(electiveEvidence, /선택한 관심 분야 · 문화·예술/);
assert.doesNotMatch(electiveEvidence, /연결된 강의평이 없어요|data-plan-evidence-course="auto-section"/);
const reviewedElective = structuredClone(withElective);
reviewedElective.sections[1].evidenceCount = 1;
assert.match(planEvidenceHTML(reviewedElective), /data-plan-evidence-course="auto-section"/);
assert(partialEvidence.includes("적합도 95점"));
assert(!partialEvidence.includes("적합도 50점"));
assert(
  partialEvidence.includes(
    '<details class="plan-evidence-unscored"><summary>성향 미확정 2개',
  ),
);
assert(partialEvidence.includes("평가가 엇갈림"));
assert(partialEvidence.includes("항목 근거 없음"));
assert(
  partialEvidence.indexOf("적합도 95점") <
    partialEvidence.indexOf("성향 미확정 2개"),
);
const noTaste = structuredClone(before);
noTaste.metrics.observedFit = null;
noTaste.metrics.evidenceCoverage = null;
noTaste.metrics.activeMatchCount = 0;
const noTasteHTML = planComparisonHTML([noTaste], 0);
assert(
  !noTasteHTML.includes("null%"),
  "Indifference must not render a null percentage",
);
assert(noTasteHTML.includes("취향 미선택"));
assert.equal(
  (noTasteHTML.match(/data-compare-plan=/g) || []).length,
  1,
  "Only one real plan exists",
);
assert(validComparisonMetrics(before));
for (const mutate of [
  (p) => (p.metrics = null),
  (p) => (p.metrics.freeDays = [1, 1, 2, 3]),
  (p) => (p.metrics.observedFit = 101),
  (p) => (p.metrics.gapMinutes = NaN),
  (p) => (p.metrics.days = 0),
]) {
  const invalid = structuredClone(before);
  mutate(invalid);
  assert(!validComparisonMetrics(invalid));
}
