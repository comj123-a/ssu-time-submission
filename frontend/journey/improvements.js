import {
  $,
  esc,
  api,
  error,
  initialize,
  action,
} from "./data-tools.js?v=improve-20261117";
const names = {
    chosen: "선택",
    considering: "고민 중",
    rejected: "선택 안 함",
  },
  kinds = {
    initial: "첫 기준 저장",
    "term-changed": "학기 변경",
    updated: "목록 변경",
    changed: "정보 변경",
    added: "같은 조회 범위에 추가",
    removed: "같은 조회 범위에서 사라짐",
    "scope-added": "추가 조회 범위",
    "scope-removed": "조회 범위 제외",
  };
const statuses = {
  current: "비교 후 목록으로 저장됨",
  "different-term": "다른 학기 · 직접 확인",
  "different-version": "다른 목록 버전 · 직접 확인",
  "check-required": "관련 변경 확인 필요",
  "unchanged-selected-sections": "선택한 강의의 변경 없음",
};
const formatDate = (value) => {
  const date = new Date(value);
  return Number.isNaN(date.valueOf())
    ? String(value)
    : new Intl.DateTimeFormat("ko-KR", {
        timeZone: "Asia/Seoul",
        dateStyle: "short",
        timeStyle: "medium",
      }).format(date);
};
const formatTerm = (term) =>
  !term
    ? "기준 없음"
    : `${term.year}년 ${{ 1: "1학기", 2: "2학기", summer: "여름 계절학기", winter: "겨울 계절학기" }[term.semester] || term.semester}`;
const ms = (v) => (Number.isFinite(v) ? `${v.toFixed(2)} ms` : "—");
const table = (caption, heads, rows) =>
  `<div class="audit-table-wrap" tabindex="0"><table class="audit-table"><caption>${esc(caption)}</caption><thead><tr>${heads.map((h) => `<th scope="col">${esc(h)}</th>`).join("")}</tr></thead><tbody>${rows
    .map(
      (row) =>
        `<tr><th scope="row">${row[0]}</th>${row
          .slice(1)
          .map((v) => `<td>${v}</td>`)
          .join("")}</tr>`,
    )
    .join("")}</tbody></table></div>`;
let state,
  editing,
  dirty = false,
  saving = false,
  loadingEdit = false,
  job,
  timer,
  jobRevision = 0,
  completedJob = "";
async function loadAll({ jobState = true } = {}) {
  state = await api("/api/journey/observatory");
  renderHistory();
  renderTimings();
  renderBenchmarks();
  renderChanges();
  if (jobState) showJob(state.benchmarkJob);
  $("tool-status").textContent = "현재 계정의 최신 기록입니다.";
}
function renderHistory() {
  const f = state.feedback;
  $("feedback-summary").textContent =
    `${f.summary.count}개 피드백${f.summary.count ? ` · 평균 ${f.summary.meanRating.toFixed(1)}/5 · 선택 ${f.summary.chosen}개` : ""} · ${f.notice}`;
  $("feedback-reasons").innerHTML ||= Object.entries(f.reasons)
    .map(
      ([k, n]) =>
        `<label class="check-row"><input type="checkbox" value="${k}" name="feedback-reason">${esc(n)}</label>`,
    )
    .join("");
  $("feedback-history").innerHTML = f.items.length
    ? table(
        "내 피드백 기록",
        ["일시", "시간표", "만족도·선택", "이유·의견", "관리"],
        f.items.map((r, i) => [
          esc(formatDate(r.date)),
          esc(
            r.context.plans.find((p) => p.id === r.planId)?.title || "시간표",
          ),
          `${r.value.rating}/5 · ${names[r.value.decision]}`,
          esc(
            r.value.reasons.map((k) => f.reasons[k]).join(" · ") +
              (r.value.comment ? " / " + r.value.comment : ""),
          ),
          `<button class="quiet" data-edit="${i}">수정</button><button class="quiet" data-delete="${i}">삭제</button>`,
        ]),
      )
    : "<p>아직 남긴 피드백이 없어요.</p>";
  document.querySelectorAll("[data-edit]").forEach(
    (button) =>
      (button.onclick = () =>
        action(button, async () => {
          const r = f.items[Number(button.dataset.edit)];
          await openFeedback(r.receiptId, r.planId);
        })),
  );
  document.querySelectorAll("[data-delete]").forEach(
    (button) =>
      (button.onclick = () =>
        action(button, async () => {
          const r = f.items[Number(button.dataset.delete)];
          if (!confirm("이 피드백을 삭제할까요?")) return;
          await api(`/api/journey/feedback/${r.id}`, {}, "DELETE");
          if (editing?.receipt === r.receiptId && editing.plan === r.planId) {
            editing = null;
            dirty = false;
            $("feedback-edit").hidden = true;
          }
          await loadAll();
        })),
  );
}
async function openFeedback(receipt, plan, { force = false } = {}) {
  if (saving || loadingEdit) return;
  if (dirty && !force && !confirm("저장하지 않은 의견을 버리고 불러올까요?"))
    return;
  loadingEdit = true;
  try {
    const value = await api(
      `/api/journey/feedback?receiptId=${encodeURIComponent(receipt)}&planId=${encodeURIComponent(plan)}`,
    );
    editing = { receipt, plan, revision: value.revision };
    const item = state.feedback.items.find(
      (r) => r.receiptId === receipt && r.planId === plan,
    );
    const p = item?.context.plans.find((p) => p.id === plan);
    $("feedback-plan-title").textContent =
      p?.title || "결과 화면에서 선택한 시간표";
    $("feedback-plan-description").textContent = p
      ? `${p.credits}학점 · ${p.sections.map((s) => s.courseName).join(" · ")}`
      : "제시된 추천 결과에 연결해 저장합니다.";
    $("feedback-rating").value = String(value.value?.rating || 3);
    $("feedback-decision").value = value.value?.decision || "considering";
    $("feedback-comment").value = value.value?.comment || "";
    document
      .querySelectorAll("[name=feedback-reason]")
      .forEach(
        (el) => (el.checked = !!value.value?.reasons.includes(el.value)),
      );
    $("feedback-edit").hidden = false;
    dirty = false;
    $("feedback-status").textContent = value.revision
      ? "저장한 피드백을 불러왔어요."
      : "새 피드백을 작성해 주세요.";
  } finally {
    loadingEdit = false;
  }
}
$("feedback-form").oninput = () => {
  dirty = true;
};
$("feedback-form").onsubmit = (e) => {
  e.preventDefault();
  if (!editing || saving || loadingEdit) return;
  saving = true;
  const selected = { ...editing };
  const form = $("feedback-form"),
    controls = [...form.querySelectorAll("input,select,textarea,button")];
  const body = {
    receiptId: selected.receipt,
    planId: selected.plan,
    expectedRevision: selected.revision,
    rating: Number($("feedback-rating").value),
    decision: $("feedback-decision").value,
    reasons: [
      ...document.querySelectorAll("[name=feedback-reason]:checked"),
    ].map((el) => el.value),
    comment: $("feedback-comment").value,
  };
  controls.forEach((el) => (el.disabled = true));
  action($("save-feedback"), async () => {
    const value = await api("/api/journey/feedback", body, "PUT");
    editing.revision = value.revision;
    dirty = false;
    $("feedback-status").textContent =
      value.message || "저장한 피드백을 확인했어요.";
    await loadAll();
  }).finally(() => {
    saving = false;
    controls.forEach((el) => (el.disabled = false));
  });
};
$("reload-feedback").onclick = () =>
  action(
    $("reload-feedback"),
    () => editing && openFeedback(editing.receipt, editing.plan),
  );
function renderTimings() {
  $("timings").innerHTML = state.timings.length
    ? table(
        "최근 요청 30개 · 현재 계정",
        [
          "일시",
          "필수 과목",
          "결과",
          "자료 준비",
          "탐색",
          "전체 계산",
          "캐시",
          "반환 조합",
        ],
        state.timings.map((r) => [
          esc(formatDate(r.date)),
          r.requiredCount,
          esc(r.status + (r.errorCode ? " · " + r.errorCode : "")),
          ms(r.preparationMs),
          ms(r.searchMs),
          ms(r.totalMs ?? r.responseMs),
          r.cacheHit ? "사용" : "미사용",
          r.plans ?? "—",
        ]),
      )
    : "<p>추천을 실행하면 측정 기록이 표시됩니다.</p>";
}
function renderBenchmarks() {
  const old = $("benchmark-history").value;
  $("benchmark-history").innerHTML = state.benchmarks
    .map(
      (r) =>
        `<option value="${r.id}">${esc(formatDate(r.date))} · ${r.report.cases?.length || 0}개 비교</option>`,
    )
    .join("");
  if (state.benchmarks.some((r) => r.id === old))
    $("benchmark-history").value = old;
  renderBenchmark();
}
function renderBenchmark() {
  const item = state.benchmarks.find(
    (r) => r.id === $("benchmark-history").value,
  );
  if (!item) {
    $("benchmark-report").innerHTML = "<p>아직 성능 검사 기록이 없어요.</p>";
    return;
  }
  const r = item.report;
  $("benchmark-report").innerHTML =
    `<p class="small-note">${esc(r.notice)}</p><p>전체 ${ms(r.durationMs)} · OR-Tools 준비 ${ms(r.solverPreparationMs)} · 캐시 ${r.cache.requests}회 평균 ${ms(r.cache.meanLookupMs)} · 동시 계산 ${r.concurrency.requests}건 ${ms(r.concurrency.wallMs)}</p>` +
    table(
      "고정 시나리오별 측정",
      ["시나리오", "엔진", "실행 시간", "탐색 상태", "조합 수", "제약 검사"],
      r.cases.map((c) => [
        esc(c.scenario),
        esc(c.requestedSolver + " / " + c.engine),
        ms(c.elapsedMs),
        esc(c.status) +
          (c.rankingComplete ? " · 전체 탐색" : " · 제한/조기 반환"),
        c.candidateCount,
        c.correctnessChecked ? "통과" : "미확인",
      ]),
    ) +
    '<p class="small-note">교양 후보 제한과 탐색 시간·노드 제한은 유지합니다. 서로 다른 엔진의 노드 수는 같은 단위가 아닙니다.</p>' +
    table(
      "프로파일에서 누적 시간이 큰 함수",
      ["시나리오·엔진", "함수", "호출 수", "자체 시간", "누적 시간"],
      r.cases.flatMap((c) =>
        (c.hotspots || []).map((h) => [
          esc(c.scenario + " · " + c.engine),
          esc(h.function),
          h.calls,
          ms(h.selfMs),
          ms(h.cumulativeMs),
        ]),
      ),
    );
}
function showJob(value) {
  clearTimeout(timer);
  job = value;
  const active =
    !!job && ["queued", "running", "committing"].includes(job.state);
  $("run-benchmark").disabled = active;
  $("cancel-benchmark").hidden =
    !active || job.state === "committing" || job.cancelRequested;
  $("benchmark-progress").hidden = !job;
  if (!job) {
    $("benchmark-status").textContent = "작업 없음";
    return;
  }
  const phase =
    {
      completed: "성능 검사 완료",
      failed: "성능 검사 실패",
      cancelled: "측정 취소됨",
      interrupted: "서버 재시작으로 중단됨",
    }[job.state] || job.phase;
  $("benchmark-status").textContent =
    phase +
    (job.cancelRequested ? " · 취소 처리 중" : "") +
    (job.total ? ` · ${job.completed}/${job.total}` : "") +
    (job.result?.message ? " · " + job.result.message : "");
  if (active && job.total) {
    $("benchmark-progress").max = job.total;
    $("benchmark-progress").value = job.completed;
  } else if (active) $("benchmark-progress").removeAttribute("value");
  else {
    $("benchmark-progress").max = 1;
    $("benchmark-progress").value = job.state === "completed" ? 1 : 0;
  }
  if (active)
    timer = setTimeout(() => refreshJob().catch((e) => error(e.message)), 1200);
}
async function refreshJob() {
  const revision = ++jobRevision;
  const value = (await api("/api/journey/benchmark/job")).job;
  if (revision !== jobRevision) return;
  showJob(value);
  if (value?.state === "completed" && completedJob !== value.id) {
    completedJob = value.id;
    await loadAll({ jobState: false });
    $("benchmark-history").value =
      value.result?.benchmarkId || $("benchmark-history").value;
    renderBenchmark();
  }
}
$("run-benchmark").onclick = () =>
  action($("run-benchmark"), async () => {
    try {
      showJob(await api("/api/journey/benchmark", {}));
    } finally {
      await refreshJob();
    }
  }).finally(() => {
    if (job && ["queued", "running", "committing"].includes(job.state))
      $("run-benchmark").disabled = true;
  });
$("refresh-benchmark").onclick = () =>
  action($("refresh-benchmark"), refreshJob);
$("cancel-benchmark").onclick = () =>
  action($("cancel-benchmark"), async () => {
    if (!job) return;
    ++jobRevision;
    try {
      showJob(await api(`/api/journey/benchmark/${job.id}/cancel`, {}));
    } finally {
      await refreshJob();
    }
  });
$("benchmark-history").onchange = renderBenchmark;
function renderChanges() {
  const old = $("catalog-history").value;
  $("catalog-history").innerHTML = state.changes
    .map(
      (r) =>
        `<option value="${r.id}">${esc(formatDate(r.date))} · ${esc(kinds[r.kind])} · 변경 ${r.counts.changed}</option>`,
    )
    .join("");
  if (state.changes.some((r) => r.id === old)) $("catalog-history").value = old;
  $("refresh-catalog").disabled = !state.school;
  $("open-change").disabled = !state.changes.length;
  $("catalog-status").textContent = state.school
    ? "기록을 연 이후에 불러온 학교 자료의 변경을 보관합니다. 갱신 버튼은 실제 학교 조회를 실행해요."
    : "학교 로그인 후 저장한 학교 자료를 비교할 수 있어요. 예제 체험에서는 학교에 접속하지 않습니다.";
}
async function openChange() {
  const id = $("catalog-history").value;
  if (!id) return;
  const r = await api(`/api/journey/catalog-changes/${id}`);
  const labelFields = (arr) => arr.map((k) => r.fields[k] || k).join(" · ");
  $("catalog-report").innerHTML =
    `<p class="small-note">${esc(r.notice)} ${esc(r.recommendationNotice)}</p><p>${esc(kinds[r.kind])} · ${esc(formatTerm(r.oldTerm))} → ${esc(formatTerm(r.newTerm))}</p>` +
    table(
      "분반별 변경",
      ["과목·분반", "구분", "변경 항목", "이전", "현재"],
      r.changes.map((c) => {
        const item = c.after || c.before;
        const detail = (s) =>
          !s
            ? "—"
            : esc(
                [
                  s.professors?.join(" / "),
                  s.credits + "학점",
                  s.scheduleText,
                  s.targetText,
                ]
                  .filter(Boolean)
                  .join(" · "),
              );
        return [
          esc(item.courseName + " · " + (item.division || c.id)),
          esc(kinds[c.kind]),
          esc(labelFields(c.fields)),
          detail(c.before),
          detail(c.after),
        ];
      }),
    ) +
    table(
      "현재 보관 중인 시간표의 영향",
      ["시간표", "확인 결과", "해당 강의"],
      r.planImpacts.map((p) => [
        esc(p.name),
        esc(statuses[p.status]),
        esc(
          p.sections
            .map(
              (s) =>
                s.courseName + " · " + (labelFields(s.fields) || kinds[s.kind]),
            )
            .join(" / "),
        ),
      ]),
    );
}
$("open-change").onclick = () => action($("open-change"), openChange);
$("refresh-catalog").onclick = () =>
  action($("refresh-catalog"), async () => {
    const result = await api("/api/journey/catalog-changes/refresh", {});
    await loadAll();
    if (result.changeSummary) {
      $("catalog-history").value = result.changeSummary.id;
      await openChange();
    }
    $("tool-status").textContent = result.changeSummary
      ? result.message
      : "조회 범위의 변경이 없어요. 현재 목록을 유지했어요.";
  });
$("reload-all").onclick = () => action($("reload-all"), loadAll);
window.addEventListener("beforeunload", (e) => {
  if (dirty) {
    e.preventDefault();
    e.returnValue = "";
  }
});
initialize()
  .then(async () => {
    await loadAll();
    const query = new URLSearchParams(location.search);
    if (query.has("receipt") && query.has("plan"))
      await openFeedback(query.get("receipt"), query.get("plan"));
    if (state.changes.length) await openChange();
  })
  .catch((e) => error(e.message));
