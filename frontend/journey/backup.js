import {
  $,
  esc,
  api,
  error,
  initialize,
  download,
  action,
} from "./data-tools.js?v=improve-20261117";
let preview,
  busy = false;
const names = {
  preferences: "일반 선호도",
  journey_preferences: "입력 조건",
  plans: "저장 시간표",
  review_batches: "강의평 분석 묶음",
  reviews: "원문",
  embeddings: "임베딩 벡터",
  local_review_rows: "학교 연결 원문·벡터",
  local_review_documents: "재분석 원본 문서",
  prepared_catalogs: "개설 자료",
  prepared_analyses: "준비 분석",
  prepared_reviews: "준비 원문·벡터",
  school_candidates: "학교 과목 목록",
  school_confirmations: "학교 조건 확인",
  school_academic_limits: "수강 한도",
  personal_policies: "개인 수강 정책",
  school_review_bindings: "학교 분석 연결",
  local_school_review_bindings: "개인 원문 연결",
  review_audit_scopes: "검수 묶음",
  review_audit_changes: "검수 적용값",
  review_audit_history: "검수 이력",
  evaluation_references: "평가 검수 기준",
  evaluation_runs: "평가 결과",
  recommendation_receipts: "제시한 추천 결과",
  recommendation_feedback: "추천 피드백",
  recommendation_timings: "추천 실행 시간",
  benchmark_runs: "가상 부하 측정",
  catalog_changes: "학교 자료 변경 이력",
};
function clearPreview() {
  preview = null;
  $("preview").hidden = true;
  $("restore").disabled = true;
}
async function guarded(button, fn) {
  if (busy) return;
  busy = true;
  $("backup-file").disabled = true;
  try {
    await action(button, fn);
  } finally {
    busy = false;
    $("backup-file").disabled = false;
    $("check-file").disabled = !$("backup-file").files.length;
    if (!preview) $("restore").disabled = true;
  }
}
$("export").onclick = () =>
  guarded($("export"), async () => {
    const value = await api("/api/journey/backup/export");
    download(
      value,
      `ssu-time-backup-${new Date().toISOString().slice(0, 10)}.json`,
    );
    $("tool-status").textContent = "백업 파일을 저장했어요.";
  });
$("backup-file").onchange = () => {
  if (busy) return;
  clearPreview();
  error();
  $("check-file").disabled = !$("backup-file").files.length;
};
$("check-file").onclick = () =>
  guarded($("check-file"), async () => {
    clearPreview();
    const file = $("backup-file").files[0];
    if (!file) throw Error("파일을 선택해 주세요.");
    if (file.size > 20000000) throw Error("백업 파일은 20MB 이하여야 해요.");
    let archive;
    try {
      archive = JSON.parse(await file.text());
    } catch {
      throw Error("JSON 파일을 읽지 못했어요.");
    }
    preview = await api("/api/journey/backup/preview", { archive });
    const s = preview.summary;
    $("context-note").textContent = s.academicContextMatches
      ? "학사 자료가 현재 계정과 일치합니다. 기존 기록은 유지해요."
      : "학사 자료가 현재 계정과 다릅니다. 시간표·원문 등 보관 기록은 추가하지만 학교 조건·활성 연결은 건너뜁니다.";
    const keys = Object.keys(s.added).filter(
      (k) =>
        s.added[k] ||
        s.kept[k] ||
        s.skippedAcademicData.includes(k) ||
        s.skippedHistoryData?.[k],
    );
    $("preview-table").innerHTML =
      `<table class="audit-table"><caption>추가·유지할 기록 수</caption><thead><tr><th scope="col">항목</th><th scope="col">추가</th><th scope="col">기존 유지</th><th scope="col">학교 연결 제외</th><th scope="col">이력 보관 한도 제외</th></tr></thead><tbody>${keys.map((k) => `<tr><th scope="row">${esc(names[k] || k)}</th><td>${s.added[k]}</td><td>${s.kept[k]}</td><td>${s.skippedAcademicData.includes(k) ? "예" : "—"}</td><td>${s.skippedHistoryData?.[k] || 0}</td></tr>`).join("")}</tbody></table>`;
    $("preview").hidden = false;
    $("restore").disabled = false;
    $("tool-status").textContent =
      "미리보기 완료. 추가할 항목을 확인하고 복원해 주세요.";
  });
$("restore").onclick = () =>
  guarded($("restore"), async () => {
    if (!preview) return;
    try {
      const result = await api("/api/journey/backup/restore", {
        token: preview.token,
      });
      $("tool-status").textContent = result.message;
      clearPreview();
    } catch (e) {
      clearPreview();
      throw e;
    }
  });
initialize()
  .then(() => {
    $("tool-status").textContent = "현재 계정의 자료만 백업·복원합니다.";
  })
  .catch((e) => error(e.message));
