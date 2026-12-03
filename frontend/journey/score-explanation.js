const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
export function scoreExplanationHTML(plan) {
  const b = plan.scoreBreakdown;
  if (!b || !Array.isArray(b.components) || !Number.isFinite(b.total))
    return "";
  if (
    b.components.some(
      (c) =>
        ![c.value, c.weight, c.contribution].every(
          (n) => Number.isFinite(n) && n >= 0 && n <= 100,
        ),
    )
  )
    return "";
  const coverage = Number.isFinite(b.evidenceCoverage)
    ? `선택한 취향 항목의 근거 확인 비율 ${b.evidenceCoverage}%`
    : "취향 미선택 · 근거 확인 비율 해당 없음";
  return `<details class="reason-block"><summary>추천 점수 ${esc(b.total)}점의 구성</summary><div style="overflow-x:auto"><table class="score-table"><caption>항목별 비교 점수와 최종 점수 기여도</caption><thead><tr><th scope="col">항목</th><th scope="col">항목 점수</th><th scope="col">비중</th><th scope="col">반영 점수</th></tr></thead><tbody>${b.components.map((c) => `<tr><th scope="row">${esc(c.label)}</th><td>${c.value.toFixed(1)}</td><td>${c.weight.toFixed(0)}%</td><td>${c.contribution.toFixed(2)}</td></tr>`).join("")}</tbody></table></div><p class="small-note">반영 점수를 합산한 뒤 반올림해요.</p><p class="small-note">${coverage} · ★ 항목은 취향 점수 안에서 3배 중요도로 반영합니다.</p>${b.requestedPriority !== b.appliedPriority ? `<p class="small-note">균형형 비중으로 계산했어요.</p>` : ""}</details>`;
}
