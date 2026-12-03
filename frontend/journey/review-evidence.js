// Explicitly requested excerpts only; never put review text into a draft/save.
import { evidenceChainHTML } from "./result-insights.js?v=elective-reasons-20261201";
const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const statuses = {
  mixed: "서로 다른 평가 있음",
  missing: "항목 근거 없음",
  unclear: "성향 판단 보류",
  estimated: "강의평 기반 추정",
};

export function evidenceHTML(answer, section = {}) {
  if (answer.status !== "ready")
    return `<p class="small-note">${esc(answer.message || "확인할 수 있는 근거가 없어요.")}</p>`;
  const references = answer.referenceItems?.length
    ? `<section class="review-evidence-feature"><h4>같은 과목·교수의 강의평 발췌</h4><p class="small-note">연결된 강의평의 참고 문장으로, 선택한 취향의 점수에는 반영되지 않았어요.</p>${answer.referenceItems.map((item) => `<blockquote class="review-quote">${esc(item.quote)}</blockquote>`).join("")}</section>`
    : "";
  if (!answer.groups?.length)
    return (
      references ||
      '<p class="small-note">선택한 수업 취향이 없어요. 취향을 고르고 다시 추천하면 원문과의 연결을 확인할 수 있어요.</p>'
    );
  const hasScoredQuote = (group) =>
    Number.isFinite(group.actual) && group.items?.length > 0;
  const groups = [...answer.groups].sort(
    (a, b) => Number(hasScoredQuote(b)) - Number(hasScoredQuote(a)),
  );
  const reranked = groups.filter(
    (group) => group.reranker?.status === "applied",
  ).length;
  const fallback = (answer.groups || []).some(
    (group) => group.reranker?.status === "fallback",
  );
  const reviewed = answer.meta?.engine === "reviewed-source-quotes";
  const rules = answer.meta?.engine === "analysis-source-quotes";
  const stored = answer.meta?.engine === "stored-analysis-quotes";
  return `<p class="small-note">${answer.meta?.privateReviewPilot ? "사용자 제공 캡처 · 개인 검수/교수 연결 확인 전" : answer.meta?.synthetic ? "직접 작성한 가상 강의평" : "연결된 제공 강의평"} · ${reviewed ? "검수값에 연결된 원문 근거" : rules ? "규칙 분석에 연결된 원문 근거" : stored ? "추천에 쓰인 분석 근거" : "로컬 벡터 검색"}${reranked ? " + 리랭커" : ""}${fallback ? (reranked ? " · 일부 항목은 기본 검색 사용" : " · 기본 검색 사용") : ""}</p>
    ${groups
      .map(
        (
          group,
          index,
        ) => `<details class="review-evidence-feature"${index === 0 ? " open" : ""}>
      <summary>${esc(group.label)} <span>${group.reviewStatus === "manual" ? "직접 검수 · " : ""}${esc(statuses[group.status] || "미확인")} · 분석 근거 ${esc(group.support ?? 0)}건</span></summary>
      ${group.status === "mixed" ? '<p class="small-note">평가가 상반되어 전체 성향은 확정하지 않았어요.</p>' : ""}
      ${evidenceChainHTML(
        group,
        (section.matches || []).find((m) => m.feature === group.feature),
        answer.meta?.engine,
      )}
    </details>`,
      )
      .join("")}
    ${references}
    <p class="small-note">${reviewed ? "현재 적용한 검수값과 분석값에 연결된 원문 근거예요." : rules || stored ? "현재 추천 점수를 계산할 때 사용한 분석에 연결된 원문 근거예요." : "관련 문장의 유사도와 리랭커 점수는 근거를 찾는 데 사용해요. 추천 점수는 저장된 분석값으로 계산합니다."}</p>`;
}
