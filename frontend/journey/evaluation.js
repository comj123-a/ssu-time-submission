import {
  $,
  esc,
  api,
  error,
  initialize,
  session,
  download,
  action,
} from "./data-tools.js?v=improve-20261117";
const base = "/api/journey/evaluation",
  labels = {
    low: "낮음",
    medium: "보통",
    high: "높음",
    missing: "근거 없음",
    unclear: "판단 보류",
    mixed: "상반된 평가",
  };
const scales = {
  assignment: "과제량",
  teamwork: "팀플·발표량",
  exam: "시험 부담",
  difficulty: "내용 난이도",
  grading: "학점 후함",
  attendance: "출석 엄격함",
  atmosphere: "분위기 활기참",
};
let dataset,
  selected,
  report,
  job,
  timer,
  dirty = false,
  loading = false,
  editing = false,
  finished = "";
const pct = (v) =>
  v === null || v === undefined ? "—" : `${(v * 100).toFixed(1)}%`;
const named = (v) => (v === null ? "미검수" : labels[v] || v);
const table = (caption, head, rows) =>
  `<table class="audit-table"><caption>${esc(caption)}</caption><thead><tr>${head.map((x) => `<th scope="col">${esc(x)}</th>`).join("")}</tr></thead><tbody>${rows
    .map(
      (row) =>
        `<tr><th scope="row">${row[0]}</th>${row
          .slice(1)
          .map((v) => `<td>${v}</td>`)
          .join("")}</tr>`,
    )
    .join("")}</tbody></table>`;
function showCase() {
  selected = dataset.cases.find((c) => c.id === $("case").value);
  if (!selected) return;
  $("case-text").textContent = selected.text;
  $("reference-origin").textContent =
    `${selected.courseName} · ${selected.professor} · ${selected.referenceOrigin}`;
  $("reference-fields").innerHTML = Object.keys(dataset.features)
    .map(
      (key) =>
        `<div><label for="ref-${key}">${esc(scales[key])} · 낮음↔높음</label><select id="ref-${key}" data-feature="${key}"><option value="">미검수 · 채점 제외</option>${Object.entries(
          labels,
        )
          .map(
            ([v, n]) =>
              `<option value="${v}" ${selected.labels[key] === v ? "selected" : ""}>${n}</option>`,
          )
          .join("")}</select></div>`,
    )
    .join("");
  dirty = false;
}
async function loadDataset() {
  if (loading || editing) return;
  if (dirty && !confirm("저장하지 않은 검수 기준을 버리고 불러올까요?")) return;
  loading = true;
  $("reload").disabled = true;
  $("case").disabled = true;
  $("source").disabled = true;
  try {
    const source = $("source").value;
    dataset = await api(`${base}/dataset?source=${encodeURIComponent(source)}`);
    $("dataset-notice").textContent =
      `${dataset.cases.length}개 원문 · ${dataset.notice}`;
    $("case").innerHTML = dataset.cases
      .map(
        (c, i) =>
          `<option value="${esc(c.id)}">${i + 1}. ${esc(c.courseName)} · ${esc(c.professor)}</option>`,
      )
      .join("");
    showCase();
    $("tool-status").textContent =
      "원문을 읽고 검수 기준을 저장하거나 두 분석 방식을 비교해 주세요.";
  } finally {
    loading = false;
    $("reload").disabled = false;
    $("case").disabled = false;
    $("source").disabled = false;
  }
}
async function history() {
  const data = await api(`${base}/reports`);
  const previous = $("history").value;
  $("history").innerHTML =
    '<option value="">평가 이력을 선택해 주세요</option>' +
    data.runs
      .map(
        (r) =>
          `<option value="${esc(r.id)}">${esc(r.date)} · ${r.caseCount}개 원문</option>`,
      )
      .join("");
  if (data.runs.some((r) => r.id === previous)) $("history").value = previous;
  return data.runs;
}
async function openReport(id) {
  if (!id) return;
  report = await api(`${base}/reports/${encodeURIComponent(id)}`);
  $("history").value = id;
  renderReport();
}
function renderReport() {
  const r = report.report;
  $("report-view").hidden = false;
  $("report-notice").textContent =
    `${r.caseCount}개 원문 · ${r.kind === "synthetic" ? "직접 작성한 개발 예제" : "개인 검수 자료"} · ${r.notice}`;
  $("report-model").textContent =
    `임베딩·NLI 모델: ${r.methods["sbert-hybrid"].model.model || "모델 미기록"} · 버전 ${r.methods["sbert-hybrid"].model.analysisRevision || "미기록"}`;
  $("report-case").innerHTML = report.snapshot.cases
    .map(
      (c, i) =>
        `<option value="${i}">${i + 1}. ${esc(c.courseName)} · ${esc(c.professor)}</option>`,
    )
    .join("");
  reportCase();
  $("summary").innerHTML = table(
    "방식별 전체 비교",
    [
      "분석 방식",
      "검수된 항목",
      "일치 수",
      "6분류 일치율",
      "수준 정밀도",
      "전체 수준 출력률",
    ],
    Object.entries(r.methods).map(([k, v]) => [
      k === "rules" ? "규칙" : "임베딩·NLI",
      `${v.overall.cells}/${v.overall.totalCells}`,
      v.overall.exactMatches,
      pct(v.overall.sixClassMatchRate),
      pct(v.overall.levelPrecision),
      pct(v.overall.predictionCoverage),
    ]),
  );
  $("per-feature").innerHTML = table(
    "항목별 비교 · 검수된 항목 기준",
    ["항목", "방식", "검수 수", "일치율", "수준 정밀도", "보류·근거 없음·상반"],
    Object.entries(r.features).flatMap(([key, name]) =>
      Object.entries(r.methods).map(([method, info]) => {
        const m = info.perFeature[key];
        return [
          esc(name),
          method === "rules" ? "규칙" : "임베딩·NLI",
          m.cells,
          pct(m.sixClassMatchRate),
          pct(m.levelPrecision),
          Object.entries(m.abstentions)
            .map(([k, n]) => `${labels[k]} ${n}`)
            .join(" / ") || "0",
        ];
      }),
    ),
  );
  const old = $("matrix-feature").value;
  $("matrix-feature").innerHTML = Object.entries(r.features)
    .map(([k, n]) => `<option value="${k}">${esc(n)}</option>`)
    .join("");
  if (old) $("matrix-feature").value = old;
  matrix();
  $("differences").innerHTML = table(
    "서로 다르거나 검수 기준과 다른 항목",
    ["원문 번호", "항목", "검수 기준", "규칙", "임베딩·NLI"],
    r.differences.map((d) => [
      String(d.caseIndex + 1),
      esc(r.features[d.feature]),
      esc(named(d.reference)),
      esc(named(d.rules)),
      esc(named(d["sbert-hybrid"])),
    ]),
  );
}
function matrix() {
  if (!report) return;
  const r = report.report,
    m =
      r.methods[$("matrix-method").value].perFeature[$("matrix-feature").value]
        .confusionMatrix;
  $("matrix").innerHTML = table(
    "혼동행렬 · 행: 검수 기준 / 열: 모델 출력",
    ["기준 ＼ 출력", ...r.labels.map((k) => labels[k])],
    r.labels.map((k) => [labels[k], ...r.labels.map((p) => m[k][p])]),
  );
}
function reportCase() {
  if (!report) return;
  const r = report.report,
    c = report.snapshot.cases[Number($("report-case").value)];
  if (!c) return;
  $("report-case-text").textContent = c.text;
  $("case-result").innerHTML = table(
    "평가 당시 고정한 검수 기준과 출력",
    ["항목", "검수 기준", "규칙", "임베딩·NLI"],
    Object.entries(r.features).map(([key, name]) => [
      esc(name),
      esc(named(c.labels[key])),
      esc(named(r.predictions.rules[c.id][key])),
      esc(named(r.predictions["sbert-hybrid"][c.id][key])),
    ]),
  );
}
function showJob(value) {
  job = value;
  clearTimeout(timer);
  $("job").hidden = !job;
  if (!job) return;
  const active = ["queued", "running", "committing"].includes(job.state);
  $("run").disabled = active;
  $("cancel").hidden =
    !active || job.state === "committing" || job.cancelRequested;
  $("retry").hidden = !["failed", "cancelled", "interrupted"].includes(
    job.state,
  );
  const phases = {
    completed: "평가 완료",
    cancelled: "평가 취소됨",
    failed: "평가 실패",
    interrupted: "서버 재시작으로 중단됨",
  };
  $("job-status").textContent =
    `${phases[job.state] || job.phase}${job.total ? ` · ${job.completed}/${job.total}` : ""}${job.cancelRequested ? " · 취소 처리 중" : ""}${job.result?.message ? " · " + job.result.message : ""}`;
  if (job.total) {
    $("job-progress").max = job.total;
    $("job-progress").value = job.completed;
  } else if (active) $("job-progress").removeAttribute("value");
  else {
    $("job-progress").max = 1;
    $("job-progress").value = job.state === "completed" ? 1 : 0;
  }
  if (active)
    timer = setTimeout(() => refreshJob().catch((e) => error(e.message)), 1200);
}
async function refreshJob() {
  const value = (await api(`${base}/jobs`)).job;
  showJob(value);
  if (
    value?.state === "completed" &&
    value.result?.reportId &&
    finished !== value.id
  ) {
    finished = value.id;
    const runs = await history();
    if (runs.some((r) => r.id === value.result.reportId))
      await openReport(value.result.reportId);
  }
}
$("reload").onclick = () => action($("reload"), loadDataset);
$("source").onchange = () =>
  action($("reload"), async () => {
    try {
      await loadDataset();
    } finally {
      if (dataset) $("source").value = dataset.source;
    }
  });
$("case").onchange = () => {
  if (editing) return;
  if (
    dirty &&
    !confirm("저장하지 않은 검수 기준을 버리고 다른 원문을 볼까요?")
  ) {
    $("case").value = selected.id;
    return;
  }
  showCase();
};
$("reference-fields").onchange = () => {
  dirty = true;
};
$("reference-form").onsubmit = (e) => {
  e.preventDefault();
  if (!dataset || editing || loading) return;
  if ($("source").value !== dataset.source) {
    error("선택한 평가 자료를 먼저 불러와 주세요.");
    return;
  }
  editing = true;
  const row = selected,
    source = dataset.source;
  $("case").disabled = true;
  $("source").disabled = true;
  document
    .querySelectorAll("[data-feature]")
    .forEach((el) => (el.disabled = true));
  action($("save-reference"), async () => {
    const criteria = Object.fromEntries(
      [...document.querySelectorAll("[data-feature]")].map((el) => [
        el.dataset.feature,
        el.value || null,
      ]),
    );
    dataset = await api(
      `${base}/reference`,
      {
        source,
        sourceKey: dataset.sourceKey,
        caseId: row.id,
        expectedRevision: row.referenceRevision,
        labels: criteria,
      },
      "PUT",
    );
    $("case").value = row.id;
    showCase();
    $("tool-status").textContent =
      "검수 기준을 저장했어요. 추천 적용값은 그대로 유지됩니다.";
  }).finally(() => {
    editing = false;
    $("case").disabled = false;
    $("source").disabled = false;
    document
      .querySelectorAll("[data-feature]")
      .forEach((el) => (el.disabled = false));
  });
};
$("run").onclick = () =>
  action($("run"), async () => {
    if (!dataset) throw Error("자료를 먼저 불러와 주세요.");
    if (loading || editing || $("source").value !== dataset.source)
      throw Error("선택한 평가 자료를 먼저 불러오고 저장을 마쳐 주세요.");
    if (dirty) throw Error("수정한 검수 기준을 먼저 저장해 주세요.");
    const value = await api(`${base}/run`, {
      source: dataset.source,
      datasetVersion: dataset.version,
    });
    if (value.reportId) {
      await history();
      await openReport(value.reportId);
      $("tool-status").textContent =
        "같은 자료·검수 기준·모델의 기존 평가를 불러왔어요.";
    } else showJob(value.job);
  }).finally(() => {
    if (job && ["queued", "running", "committing"].includes(job.state))
      $("run").disabled = true;
  });
$("refresh-job").onclick = () => action($("refresh-job"), refreshJob);
$("cancel").onclick = () =>
  action($("cancel"), async () => {
    try {
      showJob(await api(`${base}/jobs/${job.id}/cancel`, {}));
    } finally {
      await refreshJob();
    }
  });
$("retry").onclick = () =>
  action($("retry"), async () => {
    try {
      showJob(await api(`${base}/jobs/${job.id}/retry`, {}));
    } finally {
      await refreshJob();
    }
  });
$("open-report").onclick = () =>
  action($("open-report"), () => openReport($("history").value));
$("download-report").onclick = () => {
  if (report) download(report.report, `ssu-evaluation-${report.id}.json`);
};
$("delete-report").onclick = () =>
  action($("delete-report"), async () => {
    if (
      !report ||
      !confirm("이 평가 이력을 삭제할까요? 원문과 검수 기준은 유지됩니다.")
    )
      return;
    await api(`${base}/reports/${report.id}`, {}, "DELETE");
    report = null;
    $("report-view").hidden = true;
    await history();
  });
$("matrix-method").onchange = matrix;
$("matrix-feature").onchange = matrix;
$("report-case").onchange = reportCase;
window.addEventListener("beforeunload", (e) => {
  if (dirty) {
    e.preventDefault();
    e.returnValue = "";
  }
});
initialize()
  .then(async () => {
    const data = await api(`${base}/sources`);
    $("source").innerHTML = data.sources
      .map((s) => `<option value="${esc(s.id)}">${esc(s.name)}</option>`)
      .join("");
    if (session.user.mode === "usaint") {
      const realSource =
        data.sources.find((s) => s.kind === "connected") ||
        data.sources.find((s) => s.kind === "archive");
      if (realSource) $("source").value = realSource.id;
    }
    await loadDataset();
    await history();
    await refreshJob();
  })
  .catch((e) => error(e.message));
