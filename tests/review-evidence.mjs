import assert from "node:assert/strict";
import { evidenceHTML } from "../frontend/journey/review-evidence.js";
const text = evidenceHTML({
  status: "ready",
  meta: { synthetic: true },
  groups: [
    {
      label: "과제량",
      status: "mixed",
      items: [
        {
          relation: "different",
          quote: '<script>alert("x")</script>',
          reviewId: '<img src=x onerror="bad">',
        },
      ],
    },
  ],
});
assert.ok(text.includes("직접 작성한 가상 강의평"));
assert.ok(text.includes("서로 다른 평가 있음"));
assert.ok(text.includes("희망 수준과 다른 평가"));
assert.ok(text.includes("&lt;script&gt;"));
assert.ok(!text.includes("<script>"));
assert.ok(!text.includes("<img"));
assert.ok(
  evidenceHTML({ status: "unavailable", message: "<b>미연결</b>" }).includes(
    "&lt;b&gt;",
  ),
);
assert.ok(
  evidenceHTML({
    status: "ready",
    meta: {},
    groups: [{ label: "시험", status: "missing", items: [] }],
  }).includes("관련 문장을 찾지 못했어요"),
);
console.log("review evidence rendering: passed");
const reranked = evidenceHTML({
  status: "ready",
  meta: {},
  groups: [
    { label: "과제", items: [], reranker: { status: "applied" } },
    {
      label: "시험",
      items: [],
      reranker: { status: "fallback", reason: "<script>" },
    },
  ],
});
assert.ok(reranked.includes("로컬 벡터 검색 + 리랭커"));
assert.ok(reranked.includes("일부 항목은 기본 검색 사용"));
assert.ok(!reranked.includes("<script>"));
const fallbackOnly = evidenceHTML({
  status: "ready",
  meta: {},
  groups: [{ label: "과제", items: [], reranker: { status: "fallback" } }],
});
assert.ok(fallbackOnly.includes(" · 기본 검색 사용"));
assert.ok(!fallbackOnly.includes(" + 리랭커"));

const references = evidenceHTML({
  status: "ready",
  groups: [{ label: "시험", status: "missing", items: [] }],
  referenceItems: [{ quote: "<b>실제 발췌</b>" }],
});
assert.match(references, /선택한 취향의 점수에는 반영되지 않았어요/);
assert.match(references, /&lt;b&gt;실제 발췌&lt;\/b&gt;/);
assert.ok(!references.includes("<b>"));
