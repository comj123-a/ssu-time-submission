// Compare measured plans only. No raw review text is stored by these helpers.
const esc = (v) =>
  String(v ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const days = ["월", "화", "수", "목", "금"];
const clock = (n) =>
  Number.isInteger(n)
    ? `${String(Math.floor(n / 60)).padStart(2, "0")}:${String(n % 60).padStart(2, "0")}`
    : "미확인";
const fit = (n) => (Number.isFinite(n) ? `${n}점` : "근거 부족");
const tasteFit = (metrics) =>
  metrics.evidenceCoverage === null || metrics.activeMatchCount === 0
    ? "취향 미선택"
    : fit(metrics.observedFit);
const letter = (i) => String.fromCharCode(65 + i);

export function validComparisonMetrics(plan) {
  const m = plan?.metrics;
  const percent = (n) => Number.isFinite(n) && n >= 0 && n <= 100;
  return Boolean(
    m &&
    Number.isFinite(plan.score) &&
    percent(plan.score) &&
    (m.observedFit === null || percent(m.observedFit)) &&
    (m.evidenceCoverage === null || percent(m.evidenceCoverage)) &&
    Number.isInteger(m.days) &&
    m.days >= 1 &&
    m.days <= 5 &&
    Number.isInteger(m.gapMinutes) &&
    m.gapMinutes >= 0 &&
    Number.isInteger(m.earliestStart) &&
    m.earliestStart >= 540 &&
    Number.isInteger(m.latestEnd) &&
    m.latestEnd <= 1440 &&
    m.latestEnd > m.earliestStart &&
    Array.isArray(m.freeDays) &&
    new Set(m.freeDays).size === m.freeDays.length &&
    m.freeDays.every((d) => Number.isInteger(d) && d >= 0 && d <= 4) &&
    m.days + m.freeDays.length === 5,
  );
}

function addedElectives(plan) {
  return plan.sections.filter((section) =>
    plan.addedCourseIds?.includes(section.courseId),
  );
}

function generalReasonCaption(section, reason, selectedFields) {
  const fields = section?.generalFields || [];
  const selected = fields.filter((field) => selectedFields.includes(field));
  const fieldLabel = (names) =>
    names.map((name) => name.replace(/^\[[^\]]+\]\s*/, "")).join(", ");
  const parts = [];
  if (selected.length) parts.push(`선택한 관심 분야 · ${fieldLabel(selected)}`);
  else if (fields.length) parts.push(`개설 분야 · ${fieldLabel(fields)}`);
  if (reason?.categoryPrioritized) parts.push("선택한 이수구분 우선");
  if (!parts.length) parts.push(reason ? "학점·시간 조건 고려" : "교양선택");
  if (reason?.keywordMatch > 0)
    parts.push(`관심 키워드 유사도 ${reason.keywordMatch}점`);
  return parts.join(" · ");
}

export function generalReasonHTML(plan, selectedFields = []) {
  if (!plan.generalReasons.length)
    return "<p>교양을 자동 추가하지 않았어요.</p>";
  return plan.generalReasons
    .map((reason) => {
      const section = plan.sections.find((s) => s.courseId === reason.courseId);
      const credit = Number.isFinite(section?.credits)
        ? ` ${section.credits}학점`
        : "";
      return `<p><strong>${esc(reason.courseName + credit)}</strong><br>${esc(generalReasonCaption(section, reason, selectedFields))}</p>`;
    })
    .join("");
}

function creditBreakdown(plan, electives) {
  const addedCredits = electives.reduce(
    (sum, section) => sum + section.credits,
    0,
  );
  return `직접 선택 ${plan.credits - addedCredits}학점 + 자동 교양 ${addedCredits}학점`;
}

export function planCreditSummaryHTML(plan) {
  const electives = addedElectives(plan);
  const names = electives.map(
    (section) => `${section.courseName} ${section.credits}학점`,
  );
  return `<p class="plan-credit-line"><strong>${esc(plan.credits)}학점</strong> · ${esc(creditBreakdown(plan, electives))}</p>${names.length ? `<p class="plan-elective-line">자동 추가 · ${names.map(esc).join(" · ")}</p>` : ""}`;
}

function evidenceCourseCount(sections) {
  const confirmed = sections.filter((section) =>
    section.matches?.some((match) => Number.isFinite(match.actual)),
  ).length;
  return `${confirmed}/${sections.length}과목`;
}

function selectedCourseEvidence(plan) {
  return evidenceCourseCount(
    plan.sections.filter(
      (section) => !plan.addedCourseIds?.includes(section.courseId),
    ),
  );
}

export function recommendationOverviewHTML(plan, selected) {
  const electives = addedElectives(plan);
  const hasTaste = Number.isFinite(plan.metrics.evidenceCoverage);
  return `<section class="result-at-glance panel" aria-label="${letter(selected)}안 요약"><div class="result-credit"><span class="result-badge">${letter(selected)}안 · ${esc(plan.title)}</span><div class="big">${esc(plan.credits)}<small>학점</small></div></div><div class="result-credit-detail"><p>${esc(creditBreakdown(plan, electives))}</p>${electives.length ? `<ul class="result-added-courses" aria-label="자동 추가한 교양">${electives.map((s) => `<li>${esc(s.courseName)} <span>${esc(s.credits)}학점</span></li>`).join("")}</ul>` : ""}</div>${hasTaste ? `<div class="result-evidence-highlight"><strong>직접 선택 ${selectedCourseEvidence(plan)} 강의평 반영</strong><button type="button" class="secondary" data-plan-evidence="${selected}">이 안의 강의평 근거</button></div>` : ""}</section>`;
}

export function planComparisonHTML(plans, selected) {
  if (!plans.length) return "";
  const rows = [
    [
      "핵심 특징",
      (p) => (p.summary?.highlights || []).join(" · ") || "아래 지표로 비교",
    ],
    ["총 학점", (p) => `${p.credits}학점`],
    [
      "자동 추가 교양",
      (p) =>
        addedElectives(p)
          .map((section) => `${section.courseName} ${section.credits}학점`)
          .join(" · ") || "없음",
    ],
    ["등교일", (p) => `주 ${p.metrics.days}일`],
    [
      "공강일",
      (p) => p.metrics.freeDays.map((d) => days[d]).join("·") || "없음",
    ],
    ["첫 수업", (p) => clock(p.metrics.earliestStart)],
    ["마지막 수업", (p) => clock(p.metrics.latestEnd)],
    ["수업 사이 빈 시간", (p) => `${p.metrics.gapMinutes}분`],
    [
      "취향 적합도",
      (p) =>
        p.metrics.evidenceCoverage === 0 ? "미산정" : tasteFit(p.metrics),
    ],
    [
      "직접 선택 과목의 강의평 근거",
      (p) =>
        Number.isFinite(p.metrics.evidenceCoverage)
          ? selectedCourseEvidence(p)
          : "취향 미선택",
      true,
    ],
    ["추천 비교 점수", (p) => fit(p.score)],
  ];
  const values = rows.map(([name, format, showEvidence]) => {
    const cells = plans.map((plan, i) => {
      const control =
        showEvidence && Number.isFinite(plan.metrics.evidenceCoverage)
          ? `<button type="button" class="quiet comparison-evidence-button" data-plan-evidence="${i}" aria-label="${letter(i)}안 취향 근거 보기">근거 보기</button>`
          : "";
      return `<td${i === selected ? ' class="selected-plan"' : ""}>${esc(format(plan))}${control}</td>`;
    });
    return `<tr><th scope="row">${name}</th>${cells.join("")}</tr>`;
  });
  return `<section class="panel comparison-panel" aria-labelledby="plan-comparison-title"><h2 id="plan-comparison-title">추천안 한눈에 비교</h2><p class="small-note">같은 조건으로 계산한 ${plans.length}개 안이에요.</p><div class="comparison-scroll" tabindex="0" role="region" aria-label="추천안 비교표"><table class="score-table plan-comparison"><caption>현재 조건의 시간표별 학점·생활 시간·취향 비교</caption><thead><tr><th scope="col">비교 항목</th>${plans.map((p, i) => `<th scope="col"${i === selected ? ' class="selected-plan"' : ""}><button type="button" class="quiet" data-compare-plan="${i}" aria-pressed="${i === selected}">${letter(i)}안 보기</button><small>${esc(p.title)}</small></th>`).join("")}</tr></thead><tbody>${values.join("")}</tbody></table></div><p class="small-note">취향 적합도는 강의평에서 확인된 항목을 기준으로 계산해요. 항목별 확인 비율과 원문은 ‘근거 보기’에서 확인할 수 있어요.</p></section>`;
}

export function changedSections(before, after) {
  const old = new Map(before.sections.map((s) => [s.courseId, s]));
  const next = new Map(after.sections.map((s) => [s.courseId, s]));
  const meetings = (s) =>
    JSON.stringify(
      s.meetings
        .map((m) => [m.day, m.start, m.end])
        .sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2]),
    );
  const changes = [];
  for (const [id, s] of old) {
    const n = next.get(id);
    if (!n)
      changes.push({
        kind: "removed",
        name: s.courseName,
        before: s,
        after: null,
      });
    else if (
      n.id !== s.id ||
      n.professor !== s.professor ||
      meetings(n) !== meetings(s)
    )
      changes.push({
        kind: "changed",
        name: s.courseName,
        before: s,
        after: n,
      });
  }
  for (const [id, s] of next)
    if (!old.has(id))
      changes.push({
        kind: "added",
        name: s.courseName,
        before: null,
        after: s,
      });
  return changes;
}

export function tasteDeltaHTML(comparison, current) {
  if (!comparison) return "";
  const before = comparison.beforeReevaluated;
  const changes = changedSections(before, current);
  const describe = (s) =>
    s
      ? `${s.professor} · ${s.division}분반 · ${s.meetings.map((m) => `${days[m.day]} ${clock(m.start)}–${clock(m.end)}`).join(" / ")}`
      : "이 조합에 없음";
  const oldFit = before.metrics.observedFit,
    newFit = current.metrics.observedFit;
  const delta =
    Number.isFinite(oldFit) && Number.isFinite(newFit) ? newFit - oldFit : null;
  return `<section class="taste-delta" aria-labelledby="taste-delta-title"><h3 id="taste-delta-title">취향 변경 전후</h3><p>${esc(comparison.label)} · ${esc(comparison.changeLabel)}</p><div class="delta-metrics"><div><span>이전 조합</span><strong>${tasteFit(before.metrics)}</strong></div><span aria-hidden="true">→</span><div><span>현재 조합</span><strong>${tasteFit(current.metrics)}</strong></div></div><p class="small-note">두 조합 모두 변경 후 취향으로 다시 계산한 적합도예요.${delta !== null ? ` 차이 ${delta > 0 ? "+" : ""}${delta}점.` : " 선택한 취향이나 확인된 근거가 없어 점수 차이를 계산하지 않았어요."} 항목별 근거 범위가 다를 수 있어요.</p>${changes.length ? `<ul class="section-changes">${changes.map((c) => `<li><strong>${esc(c.name)}</strong><span>이전: ${esc(describe(c.before))}</span><span>현재: ${esc(describe(c.after))}</span></li>`).join("")}</ul>` : "<p>교수·분반·시간 구성은 같아요. 취향이 바뀌어도 현재 조건에서 같은 조합이 선택될 수 있어요.</p>"}<button type="button" class="quiet" id="clear-taste-comparison">비교 표시 닫기</button></section>`;
}

export function tasteEditorHTML(features) {
  return `<details class="panel taste-editor"><summary>취향을 바꿔 추천 비교하기</summary><p class="small-note">한 항목을 바꿔 실제로 다시 추천해요. 선택 과목·시간·학점·잠금은 유지하고, 적용한 취향은 현재 조건에도 저장돼요.</p><form id="taste-compare-form"><div class="taste-editor-fields"><label for="compare-feature">바꿀 항목<select id="compare-feature">${Object.entries(
    features,
  )
    .map(([key, [name]]) => `<option value="${key}">${esc(name)}</option>`)
    .join(
      "",
    )}</select></label><label for="compare-level">원하는 수준<select id="compare-level"></select></label><label class="compare-important" for="compare-important"><input id="compare-important" type="checkbox" /> ★ 중요하게 반영</label></div><button class="primary" type="submit" id="compare-taste-submit">적용하고 전후 비교</button><p id="taste-compare-status" role="status"></p></form></details>`;
}

const levels = {
  assignment: ["과제량 적음", "과제량 보통", "과제량 많음"],
  teamwork: ["팀플·발표 적음", "팀플·발표 보통", "팀플·발표 많음"],
  exam: ["시험 부담 낮음", "시험 부담 보통", "시험 부담 높음"],
  difficulty: ["쉬운 편", "보통 난이도", "어려운 편"],
  grading: ["학점 부여 엄격", "학점 부여 보통", "학점 부여 후함"],
  attendance: ["출석 자율적", "출석 관리 보통", "출석 엄격"],
  atmosphere: ["차분함", "보통 분위기", "활기참"],
};
export function featureLevel(key, value) {
  if (!Number.isFinite(value)) return "미확정";
  return levels[key]?.[value < 0.34 ? 0 : value < 0.67 ? 1 : 2] || "미확정";
}

export function planEvidenceHTML(plan, selectedFields = []) {
  const sections = plan.sections.filter((section) => section.matches.length);
  if (!sections.length) return "<p>선택한 수업 취향이 없어요.</p>";

  const electives = addedElectives(plan).filter(
    (section) =>
      !section.evidenceCount &&
      !section.matches.some((match) => Number.isFinite(match.actual)),
  );
  const electiveNotes = electives.map((section) => {
    const reason = plan.generalReasons?.find(
      (item) => item.courseId === section.courseId,
    );
    return `<p><strong>${esc(section.courseName)} ${esc(section.credits)}학점</strong><br>${esc(generalReasonCaption(section, reason, selectedFields))}</p>`;
  });
  const reviewSections = sections.filter((section) => !electives.includes(section));
  const courses = reviewSections.map((section) => {
    const scored = [];
    const unscored = [];
    for (const match of section.matches) {
      const observed = Number.isFinite(match.actual);
      const request = `희망 · ${featureLevel(match.feature, match.wanted)}`;
      const profileStatus =
        section.reviewProfile?.featureProfiles?.[match.feature]?.status;
      const result = observed
        ? `분석 · ${featureLevel(match.feature, match.actual)} · 적합도 ${fit(match.fit)}`
        : profileStatus === "mixed"
          ? "평가가 엇갈림"
          : profileStatus === "unclear" || match.support > 0
            ? "판단 보류"
            : "항목 근거 없음";
      const row = `<li><strong>${esc(match.label)}${match.importance > 1 ? " ★" : ""}</strong><span>${esc(request)}</span><span>${esc(result)}</span></li>`;
      (observed ? scored : unscored).push(row);
    }
    const hasReviews = section.evidenceCount > 0 || scored.length > 0;
    const summary = scored.length
      ? `<ul class="plan-evidence-matches">${scored.join("")}</ul>`
      : `<p class="small-note">${hasReviews ? "선택한 취향에 반영한 항목이 없어요." : "연결된 강의평이 없어요."}</p>`;
    const pending = unscored.length
      ? `<details class="plan-evidence-unscored"><summary>성향 미확정 ${unscored.length}개</summary><ul class="plan-evidence-matches">${unscored.join("")}</ul></details>`
      : "";
    return `<section class="reason-block plan-evidence-course"><h3>${esc(section.courseName)}</h3><p class="small-note">${esc(section.professor)} · ${esc(section.division)}분반</p>${summary}${hasReviews ? `<div data-plan-evidence-course="${esc(section.id)}"></div>` : ""}${pending}</section>`;
  });
  const electiveBlock = electiveNotes.length
    ? `<section class="reason-block" aria-labelledby="evidence-electives-title"><h3 id="evidence-electives-title">자동 추가 교양의 추천 이유</h3>${electiveNotes.join("")}</section>`
    : "";
  return `<div class="plan-evidence-summary"><strong>취향 적합도 ${tasteFit(plan.metrics)}</strong><span>전체 강의평 근거 반영 ${evidenceCourseCount(plan.sections)}</span><span>선택 항목의 근거 확인 ${esc(plan.metrics.evidenceCoverage)}%</span></div><p class="small-note">확정된 항목의 원문과 적합도를 먼저 보여줘요. ★ 항목은 적합도와 근거 확인 비율에서 비중이 더 커요.</p>${courses.join("")}${electiveBlock}`;
}

export function evidenceChainHTML(group, match, engine) {
  const manual = group.reviewStatus === "manual";
  const method = manual
    ? "직접 검수"
    : engine === "analysis-source-quotes"
      ? "규칙 분석"
      : "저장된 자동 분석";
  const known = Number.isFinite(group.actual);
  const items =
    (group.items || [])
      .map(
        (item) =>
          `<div class="review-quote"><blockquote>${esc(item.quote)}</blockquote><p class="small-note">${item.relation === "aligned" ? "희망 수준과 가까운 평가" : item.relation === "different" ? "희망 수준과 다른 평가" : "관련 문장 · 판단 보류"} · 근거 ID ${esc(item.reviewId)}</p></div>`,
      )
      .join("") ||
    '<p class="small-note">관련 문장을 찾지 못했어요. 검색 결과가 없다고 해당 성향이 없다는 뜻은 아니에요.</p>';
  return `<ol class="evidence-chain" aria-label="강의평에서 추천까지 연결"><li><h4>1. 강의평 원문</h4>${items}</li><li><h4>2. 적용된 수업 특성</h4><strong>${esc(featureLevel(group.feature, group.actual))}</strong><p class="small-note">${method}${known ? "" : " · 근거 부족 또는 판단 보류"}</p></li><li><h4>3. 내가 원하는 수업</h4><strong>${esc(featureLevel(group.feature, group.wanted))}</strong><p class="small-note">${match?.importance > 1 ? "★ 중요 항목" : "일반 중요도"}</p></li><li><h4>4. 추천에 반영</h4><strong>${known && Number.isFinite(match?.fit) ? `항목 적합도 ${match.fit}점` : "확인된 적합도 없음"}</strong><p class="small-note">${known ? "다른 취향 항목과 중요도를 함께 계산해요." : "성향을 확정하지 않고 순위 계산에서는 중립 처리해요."}</p></li></ol>`;
}
