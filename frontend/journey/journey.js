import {
  renderSubjectSelection,
  renderTimePreferences,
  renderTastePreferences,
  renderElectivePreferences,
} from "./simple-flow.js?v=school-identity-20261203";
import { enhanceControls } from "./ui-components.js?v=minty-20261015";
import { calendarBounds, START_MINUTE, END_MINUTE } from "./calendar-utils.js";
import { evidenceHTML } from "./review-evidence.js?v=elective-reasons-20261201";
import { scoreExplanationHTML } from "./score-explanation.js?v=elective-reasons-20261201";
import { mountReviewConnection } from "./review-connection.js?v=improve-20261117";
import {
  planComparisonHTML,
  planCreditSummaryHTML,
  planEvidenceHTML,
  generalReasonHTML,
  recommendationOverviewHTML,
  tasteEditorHTML,
  tasteDeltaHTML,
  changedSections,
  validComparisonMetrics,
} from "./result-insights.js?v=elective-evidence-20261203";
import {
  checkRecoveryRequest,
  checkReplacement,
  checkActionResult,
  stable,
} from "./journey-actions.js?v=credit-20261015";
import {
  validBlockedTimes,
  validEarliest,
  catalogPins,
  planMatchesPins,
  planMatchesTimes,
} from "./personal-constraints.js";
const $ = (id) => document.getElementById(id);
const page = document.body.dataset.page;
const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const days = ["월", "화", "수", "목", "금"];
const planLetter = (plan) =>
  String.fromCharCode(
    65 + Math.max(0, result?.plans?.findIndex((p) => p.id === plan.id) ?? 0),
  );
const draftKey = "ssutime-desktop-draft-v1";
const saveAttemptKey = "ssutime-desktop-save-attempt-v1";
const schoolStudentKey = "ssutime-tab-school-student";
const steps = ["courses", "basics", "needs", "general", "results"];
const stepNames = [
  "과목 선택",
  "시간·학점",
  "수업 취향",
  "교양 설정",
  "시간표",
];
const features = {
  assignment: [
    "과제량",
    "어느 정도의 과제량을 선호하나요?",
    ["적은 편", "보통", "많은 편"],
  ],
  teamwork: [
    "팀플·발표",
    "팀 프로젝트와 발표는 어느 정도가 좋나요?",
    ["적은 편", "보통", "많은 편"],
  ],
  exam: [
    "시험 부담",
    "시험 준비 부담은 어느 정도가 좋나요?",
    ["낮은 편", "보통", "높은 편"],
  ],
  difficulty: [
    "수업 난이도",
    "내용이 쉬운 수업과 도전적인 수업 중 무엇을 원하나요?",
    ["쉬운 편", "보통", "도전적인 편"],
  ],
  grading: [
    "학점 부여",
    "학점 부여 성향은 어느 쪽을 선호하나요?",
    ["엄격한 편", "보통", "후한 편"],
  ],
  attendance: [
    "출석",
    "출석 관리는 어느 정도가 좋나요?",
    ["자율적인 편", "보통", "엄격한 편"],
  ],
  atmosphere: [
    "수업 분위기",
    "어떤 분위기에서 배우고 싶나요?",
    ["차분한 편", "보통", "활기찬 편"],
  ],
};
let session = null,
  bootstrap = null,
  draft = null,
  result = null,
  resultRequest = null,
  planIndex = 0,
  busy = false;
let tasteComparison = null;
let comparisonFeature = "assignment";
let tasteUndo = null;
const defaults = (owner) => ({
  version: 1,
  owner,
  dataVersion: bootstrap?.dataVersion,
  courseIds: [],
  pins: {},
  blockedTimes: [],
  earliestStart: START_MINUTE,
  goalCredits: 15,
  timeMode: "any",
  distribution: "any",
  priority: "balanced",
  preferredFreeDays: [],
  hardDays: false,
  targets: Object.fromEntries(
    Object.keys(features).map((key) => [key, { value: null, weight: 1 }]),
  ),
  general: {
    autoAdd: true,
    keywords: "",
    priorityCategory: "any",
    excludedCourseIds: [],
    fields: [],
  },
});
const error = (message) => {
  $("page-error").textContent = message;
  $("page-error").hidden = !message;
};
async function request(
  path,
  body,
  method = body === undefined ? "GET" : "POST",
) {
  let response;
  const controller = new AbortController();
  const timeout = setTimeout(
    () => controller.abort(),
    path === "/api/journey/prepare-general"
      ? 360000
      : path === "/api/journey/elective-options"
        ? 120000
        : path.includes("prepare-") ||
            path === "/api/auth/usaint" ||
            path.endsWith("search-subjects") ||
            path.endsWith("search-electives")
          ? 180000
          : 60000,
  );
  try {
    response = await fetch(path, {
      signal: controller.signal,
      method,
      cache: "no-store",
      headers: {
        "Content-Type": "application/json",
        ...(session?.csrf ? { "X-SSU-CSRF": session.csrf } : {}),
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
  } catch (cause) {
    if (cause?.name === "AbortError")
      throw new Error(
        "응답을 기다리는 시간이 길어졌어요. 입력은 유지되니 잠시 후 다시 시도해 주세요.",
      );
    throw new Error(
      "로컬 서버에 연결하지 못했어요. 서버 실행 상태를 확인해 주세요.",
    );
  } finally {
    clearTimeout(timeout);
  }
  let value;
  try {
    value = await response.json();
  } catch {
    throw new Error(
      "서버 응답을 온전히 확인하지 못했어요. 다시 시도해 주세요.",
    );
  }
  if (!response.ok) {
    if (response.status === 401 && steps.includes(page))
      location.replace("/login.html");
    const failure = new Error(
      value.detail?.message || "요청을 완료하지 못했어요. 다시 시도해 주세요.",
    );
    failure.status = response.status;
    failure.code = value.detail?.code;
    throw failure;
  }
  return value;
}
function loadDraft(owner, restored = undefined) {
  const initial = defaults(owner);
  try {
    const raw =
      restored === undefined
        ? sessionStorage.getItem(draftKey)
        : JSON.stringify(restored);
    if (!raw || raw.length > 16000) return initial;
    const stored = JSON.parse(raw);
    if (stored.version !== 1 || stored.owner !== owner) return initial;
    if (stored.dataVersion && stored.dataVersion !== bootstrap.dataVersion) {
      error(
        "과목 목록 버전이 바뀌었어요. 유효한 과목과 입력 조건은 유지했습니다.",
      );
    }
    const allowed = new Set(
      bootstrap.catalog.filter((c) => c.eligible).map((c) => c.id),
    );
    if (
      Array.isArray(stored.courseIds) &&
      stored.courseIds.length <= 10 &&
      stored.courseIds.every((id) => typeof id === "string")
    )
      initial.courseIds = [...new Set(stored.courseIds)].filter((id) =>
        allowed.has(id),
      );
    if (
      Number.isInteger(stored.goalCredits) &&
      stored.goalCredits >= 1 &&
      stored.goalCredits <= 30
    )
      initial.goalCredits = stored.goalCredits;
    if (["any", "early", "late"].includes(stored.timeMode))
      initial.timeMode = stored.timeMode;
    if (["any", "compact", "spread"].includes(stored.distribution))
      initial.distribution = stored.distribution;
    if (["balanced", "taste", "lifestyle"].includes(stored.priority))
      initial.priority = stored.priority;
    if (
      Array.isArray(stored.preferredFreeDays) &&
      stored.preferredFreeDays.length <= 5 &&
      stored.preferredFreeDays.every(
        (d) => Number.isInteger(d) && d >= 0 && d < 5,
      )
    )
      initial.preferredFreeDays = [...new Set(stored.preferredFreeDays)];
    if (typeof stored.hardDays === "boolean")
      initial.hardDays = stored.hardDays;
    if (validBlockedTimes(stored.blockedTimes))
      initial.blockedTimes = stored.blockedTimes.map((s) => ({ ...s }));
    if (validEarliest(stored.earliestStart))
      initial.earliestStart = stored.earliestStart;
    initial.pins = catalogPins(
      stored.pins,
      initial.courseIds,
      bootstrap.catalog,
    );
    if (
      stored.pins &&
      Object.keys(stored.pins).length !== Object.keys(initial.pins).length
    )
      error(
        "현재 목록에서 사용할 수 없는 수업 잠금을 해제했어요. 잠금 조건을 다시 확인해 주세요.",
      );
    for (const key of Object.keys(features)) {
      const item = stored.targets?.[key];
      if (
        item &&
        [null, 0.15, 0.5, 0.85].includes(item.value) &&
        [0, 1, 2, 3].includes(item.weight)
      )
        initial.targets[key] = { value: item.value, weight: item.weight };
    }
    const general = stored.general;
    if (general) {
      if (typeof general.autoAdd === "boolean")
        initial.general.autoAdd = general.autoAdd;
      if (
        typeof general.keywords === "string" &&
        general.keywords.length <= 100
      )
        initial.general.keywords = general.keywords;
      if (["any", "교양필수", "교양선택"].includes(general.priorityCategory))
        initial.general.priorityCategory = general.priorityCategory;
      if (
        Array.isArray(general.fields) &&
        general.fields.length <= 3 &&
        general.fields.every(
          (f) => typeof f === "string" && f.trim() && f.length <= 200,
        )
      )
        initial.general.fields = [...new Set(general.fields)];
      const elective = new Set(
        bootstrap.catalog
          .filter((c) => c.category.startsWith("교양"))
          .map((c) => c.id),
      );
      if (
        Array.isArray(general.excludedCourseIds) &&
        general.excludedCourseIds.length <= 30 &&
        general.excludedCourseIds.every((id) => elective.has(id))
      )
        initial.general.excludedCourseIds = [
          ...new Set(general.excludedCourseIds),
        ].filter((id) => !initial.courseIds.includes(id));
    }
  } catch {
    /* Invalid or disabled browser storage never becomes trusted form data. */
  }
  return initial;
}
function saveDraft() {
  try {
    sessionStorage.setItem(draftKey, JSON.stringify(draft));
  } catch {
    error(
      "브라우저 임시 저장을 사용할 수 없어 다음 화면에 입력을 전달하지 못합니다. 브라우저 저장 설정을 확인해 주세요.",
    );
    return false;
  }
  return true;
}
function go(name) {
  if (saveDraft()) location.href = "/" + name + ".html";
}
function setScreen(html) {
  const pilotNotice = bootstrap?.privateReviewPilot
    ? `<p class="panel small-note" role="note"><strong>제공 강의평 개인 검수</strong><br>${esc(bootstrap.reviewPilotNotice)}</p>`
    : "";
  $("screen").innerHTML = pilotNotice + html;
  enhanceControls($("screen"));
  $("screen").setAttribute("aria-busy", "false");
}
const intro = (title, subtitle) =>
  `<div class="page-intro"><div><h1>${esc(title)}</h1><p>${esc(subtitle)}</p></div><img class="mini-mascot" src="/school-mascot.png" alt="" /></div>`;
function progress() {
  const index = { courses: 0, basics: 1, needs: 1, general: 2, results: 3 }[
    page
  ];
  return `<ol class="progress" aria-label="시간표 만들기 진행 단계">${["과목 선택", "니즈 입력", "교양 추천", "시간표"].map((name, i) => `<li class="${i === index ? "active" : i < index ? "done" : ""}"${i === index ? ' aria-current="step"' : ""}><span>${i + 1}</span>${name}</li>`).join("")}</ol>`;
}
const choice = (name, value, label, checked, type = "radio") =>
  `<label class="choice"><input class="btn-check" type="${type}" name="${name}" value="${esc(value)}"${checked ? " checked" : ""} /><span class="btn btn-outline-primary">${esc(label)}</span></label>`;
const credits = () =>
  bootstrap.catalog
    .filter((c) => draft.courseIds.includes(c.id))
    .reduce((sum, c) => sum + c.credits, 0);
function openDialog(title, html) {
  $("dialog-title").textContent = title;
  $("dialog-content").innerHTML = html;
  enhanceControls($("dialog-content"));
  $("detail-dialog").showModal();
}
function attachReviewEvidence(section, container = $("dialog-content")) {
  const area = document.createElement("section");
  area.className = "review-evidence";
  const button = document.createElement("button");
  button.type = "button";
  button.className = "secondary btn btn-outline-primary";
  button.textContent = "강의평 근거 보기";
  const planEvidence = container !== $("dialog-content");
  if (planEvidence) {
    button.setAttribute("aria-label", `${section.courseName} 강의평 근거 보기`);
  }
  const content = document.createElement("div");
  content.setAttribute("aria-live", "polite");
  area.append(button, content);
  container.append(area);
  button.addEventListener("click", async () => {
    if (
      !resultRequest ||
      JSON.stringify(recommendationRequest()) !== resultRequest
    ) {
      content.textContent =
        "조건이 바뀌었어요. 다시 추천한 뒤 근거를 확인해 주세요.";
      return;
    }
    button.disabled = true;
    content.textContent = planEvidence
      ? "추천에 쓰인 강의평을 불러오고 있어요."
      : "관련 강의평을 찾고 있어요. 첫 조회에는 문장 벡터를 준비해요.";
    try {
      const meta = result.meta;
      const answer = await request("/api/journey/evidence", {
        request: JSON.parse(resultRequest),
        sectionId: section.id,
        dataVersion: meta.dataVersion,
        reviewVersion:
          meta.reviewAnalysis?.reviewVersion ||
          meta.reviewAnalysis?.analysisId ||
          meta.reviewAnalysis?.fingerprint ||
          null,
        policyVersion: meta.policyVersion || null,
        evidenceSource: planEvidence ? "stored" : "search",
      });
      if (area.isConnected) {
        content.innerHTML = evidenceHTML(answer, section);
        button.textContent = "강의평 근거";
      }
    } catch (cause) {
      if (area.isConnected) {
        content.textContent = cause.message;
        button.disabled = false;
      }
    }
  });
}
$("close-dialog").addEventListener("click", () => $("detail-dialog").close());
async function renderLogin() {
  setScreen(
    `<div class="login-layout"><div class="login-art"><img src="/school-mascot.png" alt="책을 읽는 숭실대학교 마스코트" /><h1>SSU-TIME</h1></div><section class="panel login-panel"><h1>유세인트 로그인</h1><form id="school-login"><fieldset id="login-fields" disabled><label for="student-id">아이디</label><input id="student-id" inputmode="numeric" pattern="[0-9]{4,20}" maxlength="20" autocomplete="username" required /><label for="school-password">비밀번호</label><input id="school-password" type="password" maxlength="256" autocomplete="current-password" required /><button class="primary" id="school-submit">로그인 <span aria-hidden="true">→</span></button></fieldset></form><div class="login-links"><button class="quiet" id="demo-login" disabled>예제로 살펴보기</button><a class="quiet" id="continue-session" href="/courses.html" hidden>이어서 만들기</a></div></section></div>`,
  );
  session = await request("/api/auth/me");
  if (session.user?.mode !== "usaint") {
    try {
      sessionStorage.removeItem(schoolStudentKey);
    } catch {
      /* Browser storage is optional for login. */
    }
  }
  if (session.privateReviewPilot) {
    document.querySelector(".login-panel h1").textContent = "제공 강의평 검수";
    $("school-login").hidden = true;
    $("demo-login").textContent = "제공 자료로 검수하기";
  }
  $("login-fields").disabled = false;
  $("demo-login").disabled = false;
  $("continue-session").hidden = !session.authenticated;
  const lock = (value) => {
    busy = value;
    $("login-fields").disabled = value;
    $("demo-login").disabled = value;
  };
  $("demo-login").addEventListener("click", async () => {
    if (busy) return;
    lock(true);
    $("school-password").value = "";
    error("");
    try {
      const answer = await request("/api/auth/demo", {});
      session = await request("/api/auth/me");
      if (
        answer.ok !== true ||
        !session.authenticated ||
        session.user.mode !== "sample"
      )
        throw new Error("예제 세션을 확인하지 못했어요.");
      try {
        sessionStorage.removeItem(schoolStudentKey);
      } catch {
        /* Browser storage is optional for login. */
      }
      location.href = "/courses.html";
    } catch (cause) {
      error(cause.message);
      lock(false);
    }
  });
  $("school-login").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (busy) return;
    error("");
    if (session.academicSetup?.enabled !== true) {
      $("school-password").value = "";
      error("학교 로그인 연결 준비 중입니다. 예제로 살펴볼 수 있어요.");
      return;
    }
    if (
      !confirm(
        "학사정보 조회와 로컬 저장에 동의하시겠어요? 비밀번호는 저장하지 않습니다.",
      )
    ) {
      $("school-password").value = "";
      return;
    }
    let password = $("school-password").value;
    const studentId = $("student-id").value.trim();
    $("school-password").value = "";
    lock(true);
    $("school-submit").textContent = "로그인 중…";
    try {
      const answer = await request("/api/auth/usaint", { studentId, password });
      password = "";
      if (
        answer.ok !== true ||
        answer.mode !== "usaint" ||
        answer.academicConnected !== true
      )
        throw new Error("학교 로그인 완료를 확인하지 못했어요.");
      session = await request("/api/auth/me");
      if (!session.authenticated || session.user.mode !== "usaint")
        throw new Error("학교 세션을 확인하지 못했어요.");
      try {
        sessionStorage.removeItem(draftKey);
        sessionStorage.removeItem(saveAttemptKey);
        sessionStorage.removeItem(schoolStudentKey);
        if (answer.userId === session.user.id)
          sessionStorage.setItem(
            schoolStudentKey,
            JSON.stringify({ owner: answer.userId, studentId }),
          );
      } catch {
        /* School login also works when browser storage is unavailable. */
      }
      location.href = "/courses.html";
    } catch (cause) {
      error(cause.message);
      lock(false);
      $("school-submit").textContent = "로그인";
    } finally {
      password = "";
    }
  });
}
const persistenceNotice = () =>
  session.user.recoverable
    ? "같은 학교 계정으로 재로그인하면 로컬 저장 자료를 다시 볼 수 있습니다. 학사정보가 달라지면 수강 조건 재검수가 필요합니다."
    : "예제 세션은 로그아웃 후 저장 자료 복구를 지원하지 않습니다.";
function mountSession() {
  $("head-actions").innerHTML =
    `<span class="mode-chip">${bootstrap.privateReviewPilot ? "제공 강의평 검수" : bootstrap.mode === "sample" ? "예제 체험" : "학교 로그인"}</span><a class="quiet" href="/review-audit.html?analyzer=${encodeURIComponent(bootstrap.analyzer || "rules")}">분석 검수</a><a class="quiet" href="/evaluation.html">품질 평가</a><a class="quiet" href="/backup.html">백업·복원</a><a class="quiet" href="/improvements.html">피드백·점검</a><button class="quiet" id="session-menu">세션 종료</button>`;
  enhanceControls($("head-actions"));
  if (page === "courses" && bootstrap.mode !== "usaint") {
    const saved = document.createElement("button");
    saved.type = "button";
    saved.className = "quiet";
    saved.textContent = "저장한 시간표·조건";
    saved.addEventListener("click", openSaved);
    $("head-actions").insertBefore(saved, $("session-menu"));
  }
  if (bootstrap.mode === "usaint") {
    const connection = document.createElement("button");
    connection.type = "button";
    connection.className = "quiet";
    connection.textContent = "강의평 연결·분석";
    connection.addEventListener("click", () => {
      openDialog("기존 강의평 연결·분석", '<div id="review-connection"></div>');
      mountReviewConnection($("review-connection"), request, esc);
    });
    $("head-actions").insertBefore(connection, $("session-menu"));
  }
  $("session-menu").addEventListener("click", () => {
    openDialog(
      "세션을 종료할까요?",
      `<p>${esc(persistenceNotice())} 로그아웃 자체는 DB 데이터 삭제가 아닙니다.</p><div class="action-row"><button class="secondary danger" id="delete-local">내 로컬 데이터 삭제</button><button class="primary" id="logout">로그아웃</button></div>`,
    );
    for (const [id, path, method] of [
      ["logout", "/api/auth/logout", "POST"],
      ["delete-local", "/api/account", "DELETE"],
    ]) {
      $(id).addEventListener("click", async () => {
        if (
          id === "delete-local" &&
          !confirm("현재 세션의 저장 데이터를 삭제할까요? 복구할 수 없습니다.")
        )
          return;
        $("logout").disabled = true;
        $("delete-local").disabled = true;
        try {
          const answer = await request(path, {}, method);
          if (answer.ok !== true) throw new Error("종료를 확인하지 못했어요.");
          try {
            sessionStorage.removeItem(draftKey);
            sessionStorage.removeItem(saveAttemptKey);
            sessionStorage.removeItem(schoolStudentKey);
          } catch {
            /* Server logout/deletion is already confirmed. */
          }
          location.href = "/login.html";
        } catch (cause) {
          $("detail-dialog").close();
          error(cause.message);
        }
      });
    }
  });
}
function restoreRequest(payload, dataVersion, term) {
  const currentTerm = bootstrap.schoolCatalog?.term;
  const currentSchoolTerm =
    bootstrap.mode === "usaint" &&
    bootstrap.schoolCatalog?.planningOnly &&
    term &&
    currentTerm &&
    term.year === currentTerm.year &&
    term.semester === currentTerm.semester;
  if (dataVersion !== bootstrap.dataVersion && !currentSchoolTerm)
    throw new Error(
      "저장한 학기·과목 목록이 현재 목록과 달라요. 과목을 확인해 주세요.",
    );
  if (
    !payload ||
    !Array.isArray(payload.courseIds) ||
    !payload.courseIds.length ||
    payload.courseIds.some(
      (id) => !bootstrap.catalog.some((c) => c.id === id && c.eligible),
    )
  )
    throw new Error(
      "현재 목록에 담을 수 없는 저장 과목이 있어요. 과목 선택에서 전공·교양필수 목록을 먼저 확인해 주세요.",
    );
  const prefs = payload.preferences || {};
  if (payload.analyzer !== (bootstrap.analyzer || "rules"))
    throw new Error(
      "저장한 조건과 현재 강의평 분석 방식이 달라요. 상단의 강의평 연결·분석을 확인해 주세요.",
    );
  if (
    (prefs.priority !== undefined &&
      !["balanced", "taste", "lifestyle"].includes(prefs.priority)) ||
    Object.entries(prefs.targets || {}).some(
      ([key, item]) =>
        !features[key] ||
        !item ||
        ![null, 0.15, 0.5, 0.85].includes(item.value) ||
        (item.value !== null && ![1, 2, 3].includes(item.weight)),
    )
  )
    throw new Error(
      "저장된 분석 방식·취향 조건을 현재 화면에서 그대로 표현할 수 없어요. 조건을 직접 확인해 주세요.",
    );
  const hard = prefs.hardFreeDays || [];
  const free = prefs.preferredFreeDays || [];
  // This UI has one weekday set and a hard/soft switch. Don't silently alter a richer saved constraint.
  if (
    hard.length &&
    JSON.stringify([...hard].sort()) !== JSON.stringify([...free].sort())
  )
    throw new Error(
      "현재 화면에서 그대로 표현할 수 없는 공강 조건이 있어요. 조건을 직접 확인해 주세요.",
    );
  const pins = catalogPins(
    payload.pins || {},
    payload.courseIds,
    bootstrap.catalog,
  );
  if (
    Object.keys(pins).length !== Object.keys(payload.pins || {}).length ||
    !validBlockedTimes(prefs.blockedTimes || []) ||
    !validEarliest(prefs.earliestStart ?? START_MINUTE)
  )
    throw new Error(
      "저장된 수업 잠금·개인 일정이 현재 목록과 맞지 않아요. 기존 입력은 유지합니다.",
    );
  const restored = loadDraft(session.user.id, {
    ...defaults(session.user.id),
    courseIds: payload.courseIds,
    pins,
    blockedTimes: prefs.blockedTimes || [],
    earliestStart: prefs.earliestStart ?? START_MINUTE,
    goalCredits: payload.goalCredits,
    distribution: payload.distribution,
    priority: prefs.priority,
    timeMode: prefs.timeMode,
    preferredFreeDays: free,
    hardDays: hard.length > 0,
    targets: prefs.targets,
    general: payload.general,
    dataVersion: bootstrap.dataVersion,
  });
  const selectedCredits = bootstrap.catalog
    .filter((c) => restored.courseIds.includes(c.id))
    .reduce((sum, c) => sum + c.credits, 0);
  if (
    restored.goalCredits < selectedCredits ||
    restored.goalCredits > bootstrap.student.maxCredits
  )
    throw new Error(
      "저장된 목표 학점이 현재 선택 과목·수강 한도와 맞지 않아요.",
    );
  const previous = draft;
  draft = restored;
  if (!saveDraft()) {
    draft = previous;
    return;
  }
  location.href = "/basics.html";
}
async function openSaved() {
  openDialog(
    "저장한 시간표·조건",
    '<p role="status">로컬 저장소를 확인하고 있어요.</p>',
  );
  try {
    const [plans, conditions] = await Promise.all([
      request("/api/journey/plans"),
      request("/api/journey/preferences"),
    ]);
    if (
      !Array.isArray(plans.items) ||
      plans.items.length > 20 ||
      !Object.hasOwn(conditions, "value")
    )
      throw new Error("저장 응답을 확인하지 못했어요.");
    $("dialog-content").innerHTML =
      `<p class="small-note">현재 로그인 사용자의 로컬 저장입니다. ${esc(persistenceNotice())} 저장 결과는 당시 자료 기준이며 다시 사용하면 새로 계산합니다.</p>${conditions.value ? '<button class="secondary" id="restore-preferences">저장한 조건 불러오기</button>' : ""}<div id="saved-items">${plans.items.length ? plans.items.map((p, i) => `<article class="saved-item"><h3>${esc(p.name)}</h3><p>${p.plan?.credits ?? "미확인"}학점 · ${esc(p.meta?.privateReviewPilot ? "제공 강의평 검수" : p.meta?.sample ? "예제" : "검수 자료")} ${p.meta?.dataVersion !== bootstrap.dataVersion ? "· 목록 버전 변경" : ""}</p><div class="action-row"><button class="secondary" data-restore="${i}">이 조건 다시 사용</button><button class="quiet danger" data-delete="${i}">삭제</button></div></article>`).join("") : '<p class="empty">저장한 시간표가 없어요.</p>'}</div>`;
    $("restore-preferences")?.addEventListener("click", () => {
      try {
        restoreRequest(conditions.value.request, conditions.value.dataVersion);
      } catch (cause) {
        error(cause.message);
        $("detail-dialog").close();
      }
    });
    enhanceControls($("dialog-content"));
    document.querySelectorAll("[data-restore]").forEach((button) =>
      button.addEventListener("click", () => {
        const p = plans.items[Number(button.dataset.restore)];
        try {
          restoreRequest(p.payload, p.meta.dataVersion, p.meta.term);
        } catch (cause) {
          error(cause.message);
          $("detail-dialog").close();
        }
      }),
    );
    document.querySelectorAll("[data-delete]").forEach((button) =>
      button.addEventListener("click", async () => {
        const p = plans.items[Number(button.dataset.delete)];
        if (!confirm("이 저장 시간표를 삭제할까요? 복구할 수 없습니다."))
          return;
        button.disabled = true;
        try {
          if (
            (
              await request(
                "/api/plans/" + encodeURIComponent(p.id),
                {},
                "DELETE",
              )
            ).ok !== true
          )
            throw new Error("삭제를 확인하지 못했어요.");
          await openSaved();
        } catch (cause) {
          button.disabled = false;
          error(cause.message);
        }
      }),
    );
  } catch (cause) {
    $("dialog-content").textContent = cause.message;
  }
}
async function pendingSaveId(body) {
  const { requestId, ...content } = body;
  const bytes = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(JSON.stringify(content)),
  );
  const hash = Array.from(new Uint8Array(bytes), (x) =>
    x.toString(16).padStart(2, "0"),
  ).join("");
  try {
    const raw = sessionStorage.getItem(saveAttemptKey);
    const previous = raw && raw.length < 1000 ? JSON.parse(raw) : null;
    if (
      previous?.owner === session.user.id &&
      previous.hash === hash &&
      /^[a-f0-9]{32}$/.test(previous.id)
    )
      return previous.id;
  } catch {
    /* Corrupt attempts are not trusted. */
  }
  const id = requestId || crypto.randomUUID().replaceAll("-", "");
  try {
    sessionStorage.setItem(
      saveAttemptKey,
      JSON.stringify({ owner: session.user.id, hash, id }),
    );
  } catch {
    throw new Error(
      "재시도 번호를 보관하지 못했어요. 브라우저 임시 저장 설정을 확인해 주세요. 저장 요청은 보내지 않았습니다.",
    );
  }
  return id;
}
function showSave(plan) {
  if (resultRequest !== JSON.stringify(recommendationRequest())) {
    error("잠금 조건이 바뀌었어요. 다시 추천한 뒤 저장해 주세요.");
    return;
  }
  const submitted = {
    requestId: crypto.randomUUID().replaceAll("-", ""),
    request: recommendationRequest(),
    planId: plan.id,
    name: planLetter(plan) + "안 · " + plan.title,
    dataVersion: result.meta.dataVersion,
    analysisId: result.meta.analysisId || null,
    policyVersion: result.meta.policyVersion || null,
    reviewVersion:
      result.meta.reviewAnalysis?.reviewVersion ||
      result.meta.reviewAnalysis?.analysisId ||
      result.meta.reviewAnalysis?.fingerprint ||
      null,
  };
  let saved = false,
    saving = false;
  openDialog(
    "이 시간표 저장",
    `<form id="save-plan-form"><label for="save-name">시간표 이름</label><input id="save-name" maxlength="50" required value="${esc(submitted.name)}" /><label class="check-row"><input id="save-conditions" type="checkbox" checked />선택 조건도 함께 저장</label><p class="small-note">내 로컬 DB에 저장합니다. ${esc(persistenceNotice())} 학교 비밀번호·강의평 원문은 시간표에 저장하지 않습니다.</p><p id="save-status" role="status"></p><button class="primary" id="save-submit">저장하기</button></form>`,
  );
  const activeForm = $("save-plan-form");
  activeForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (saving) return;
    saving = true;
    const wantsConditions = $("save-conditions").checked;
    error("");
    if (!saved && submitted.name !== $("save-name").value.trim()) {
      submitted.name = $("save-name").value.trim();
      submitted.requestId = crypto.randomUUID().replaceAll("-", "");
    }
    $("save-submit").disabled = true;
    $("save-name").disabled = true;
    try {
      if (!saved) {
        submitted.requestId = await pendingSaveId(submitted);
        const record = await request("/api/journey/plans", submitted);
        if (
          typeof record.id !== "string" ||
          record.plan?.id !== plan.id ||
          record.meta?.flow !== "desktop-v1"
        )
          throw new Error(
            "저장 완료 응답을 확인하지 못했어요. 같은 요청으로 다시 시도할 수 있어요.",
          );
        saved = true;
        try {
          const attempt = JSON.parse(
            sessionStorage.getItem(saveAttemptKey) || "null",
          );
          if (
            attempt?.owner === session.user.id &&
            attempt.id === submitted.requestId
          )
            sessionStorage.removeItem(saveAttemptKey);
        } catch {
          /* Confirmed server save does not depend on removing a local retry marker. */
        }
      }
      if (wantsConditions) {
        const answer = await request(
          "/api/journey/preferences",
          { request: submitted.request, dataVersion: submitted.dataVersion },
          "PUT",
        );
        if (answer.ok !== true)
          throw new Error(
            "시간표는 저장했지만 선택 조건 저장은 확인하지 못했어요.",
          );
      }
      if (!activeForm.isConnected) return;
      $("save-status").textContent = "로컬 저장을 완료했어요.";
      $("save-submit").textContent = "저장 완료";
      $("save-conditions").disabled = true;
    } catch (cause) {
      if (!activeForm.isConnected) {
        error(cause.message);
        return;
      }
      $("save-status").textContent =
        (saved
          ? "시간표는 저장됐어요. 조건 저장을 다시 시도할 수 있어요. "
          : "") + cause.message;
      $("save-submit").disabled = false;
      $("save-submit").textContent = saved
        ? "조건 저장 다시 시도"
        : "같은 요청 다시 시도";
      $("save-name").disabled = saved;
    } finally {
      saving = false;
    }
  });
}
const simpleContext = () => ({
  $,
  esc,
  progress,
  intro,
  setScreen,
  request,
  go,
  saveDraft,
  openSaved,
  credits,
  error,
  features,
  days,
  choice,
  enhanceControls,
  session,
  getBootstrap: () => bootstrap,
  setBootstrap: (value) => {
    bootstrap = value;
  },
  getDraft: () => draft,
});
function renderCourses() {
  let studentId = "";
  if (session.user.mode === "usaint") {
    try {
      const record = JSON.parse(sessionStorage.getItem(schoolStudentKey));
      if (
        record?.owner === session.user.id &&
        typeof record.studentId === "string" &&
        /^[0-9]{4,20}$/.test(record.studentId)
      )
        studentId = record.studentId;
    } catch {
      /* The school profile can still be displayed without the tab's login ID. */
    }
  }
  return renderSubjectSelection(simpleContext(), studentId);
}
const renderBasics = () => renderTimePreferences(simpleContext());
const renderNeeds = () => renderTastePreferences(simpleContext());
const renderGeneral = () => renderElectivePreferences(simpleContext());
const time = (minutes) =>
  `${Math.floor(minutes / 60)
    .toString()
    .padStart(2, "0")}:${(minutes % 60).toString().padStart(2, "0")}`;
function recommendationRequest() {
  return {
    courseIds: draft.courseIds,
    pins: draft.pins,
    goalCredits: draft.goalCredits,
    distribution: draft.distribution,
    general: draft.general,
    preferences: {
      priority: draft.priority,
      timeMode: draft.timeMode,
      preferredFreeDays: draft.preferredFreeDays,
      hardFreeDays: draft.hardDays ? draft.preferredFreeDays : [],
      blockedTimes: draft.blockedTimes,
      earliestStart: draft.earliestStart,
      targets: Object.fromEntries(
        Object.entries(draft.targets).map(([key, item]) => [
          key,
          { value: item.value, weight: item.value === null ? 0 : item.weight },
        ]),
      ),
    },
    analyzer: bootstrap.analyzer || "rules",
  };
}
const reviewMethodCaption = () =>
  result.meta.reviewAnalysis?.analysisStrategy?.startsWith("whole-review-")
    ? "원문 문맥 분석 · 임베딩 검색"
    : result.meta.reviewAnalysis?.analysisStrategy ===
        "embedding-retrieval-nli-v2"
      ? "임베딩 검색 · 원문 근거 검증"
      : "CPU SBERT 혼합 분석";
const sourceDescription = () =>
  result.meta.privateReviewPilot
    ? `사용자 제공 강의평 · ${reviewMethodCaption()} · 학기 보존/개인 검수`
    : result.meta.sample
      ? result.meta.featureSource === "review-sbert-hybrid"
        ? `가상 강의평 · ${reviewMethodCaption()}`
        : "예제 강의평 · 규칙 분석 기반"
      : result.meta.featureSource === "review-sbert-hybrid"
        ? `제공 강의평 · ${reviewMethodCaption()}`
        : result.meta.featureSource === "review-rules"
          ? "제공 강의평 · 규칙 분석"
          : result.meta.reviewAnalysis
            ? "제공 강의평 연결"
            : "강의평 미연결";
const sourceCaption = () =>
  sourceDescription() +
  (result.meta.reviewAnalysis?.reviewAudit?.changedCount
    ? ` · 직접 검수 ${result.meta.reviewAnalysis.reviewAudit.changedCount}항목 반영`
    : "");
async function renderResults() {
  tasteComparison = null;
  tasteUndo = null;
  setScreen(
    progress() +
      `<section class="panel loading-card" role="status"><img src="/school-mascot.png" alt="" /><h2>나에게 맞는 조합을 찾고 있어요.</h2><p class="muted">과목과 교양, 수업 취향과 시간 조건을 함께 비교해요.</p><div class="spinner" aria-hidden="true"></div></section>`,
  );
  const submitted = recommendationRequest();
  const answer = await request("/api/journey/recommend", submitted);
  if (
    !Array.isArray(answer.plans) ||
    answer.plans.length > 3 ||
    answer.meta?.sample !== (bootstrap.mode === "sample") ||
    answer.meta?.academicConnected !== (bootstrap.mode === "usaint") ||
    answer.meta?.dataVersion !== bootstrap.dataVersion ||
    !["complete", "limited", "infeasible"].includes(answer.meta?.status)
  )
    throw new Error(
      "추천 응답을 확인하지 못했어요. 결과를 다시 요청해 주세요.",
    );
  for (const plan of answer.plans) {
    if (
      !Array.isArray(plan.sections) ||
      !plan.sections.length ||
      !Number.isFinite(plan.credits) ||
      plan.credits > draft.goalCredits ||
      !draft.courseIds.every((id) =>
        plan.sections.some((s) => s.courseId === id),
      ) ||
      !planMatchesPins(plan, draft.pins) ||
      !planMatchesTimes(plan, draft.blockedTimes, draft.earliestStart) ||
      plan.sections.some(
        (s) =>
          !Array.isArray(s.meetings) ||
          s.meetings.some(
            (m) =>
              !Number.isInteger(m.day) ||
              !Number.isInteger(m.start) ||
              !Number.isInteger(m.end) ||
              m.day < 0 ||
              m.day > 4 ||
              m.start < START_MINUTE ||
              m.end > END_MINUTE ||
              m.start >= m.end,
          ),
      )
    )
      throw new Error("선택 과목·학점·시간 정보를 확인하지 못했어요.");
  }
  result = answer;
  resultRequest = JSON.stringify(submitted);
  planIndex = 0;
  if (!result.plans.length) {
    setScreen(
      progress() +
        intro(
          "조건을 조금 살펴볼까요?",
          "과목이나 필수 시간 조건을 바꾸면 다른 조합을 찾을 수 있어요.",
        ) +
        `<section class="panel"><h2>${result.meta.status === "limited" ? "탐색 범위 안에서 후보를 찾지 못했어요" : "조건을 만족하는 조합이 없어요"}</h2><p class="result-note">${esc(result.meta.reason)}</p><div class="action-row"><a class="secondary" href="/courses.html">과목 수정</a><a class="primary" href="/basics.html">조건 수정 →</a></div></section>`,
    );
    appendLockControls();
    appendRecoveryControl();
    return;
  }
  paintResults();
}
function tasteExplanation(plan) {
  const hasActiveTaste = Object.values(draft.targets).some(
    (target) => target.value != null && target.weight > 0,
  );
  const active = plan.sections
    .flatMap((section) => section.matches)
    .filter((match) => match.wanted != null && match.importance > 0);
  if (!hasActiveTaste)
    return "수업 취향을 상관없음으로 선택해 시간·학점 조건으로 비교했어요.";
  const known = active.filter((match) => match.actual != null);
  if (!known.length) return "시간·학점 조건을 기준으로 비교했어요.";
  const weight = known.reduce((sum, match) => sum + match.importance, 0);
  const observed = Math.round(
    (100 *
      known.reduce(
        (sum, match) =>
          sum + (1 - Math.abs(match.wanted - match.actual)) * match.importance,
        0,
      )) /
      weight,
  );
  return `취향 적합도 ${observed}점 · 근거 확인 ${known.length}/${active.length}항목`;
}
function planOverview(plan) {
  const s = plan.summary;
  const cautions = (s?.compromises || []).filter(
    (text) =>
      !text.endsWith("강의평 근거 부족") && !text.endsWith("선호는 일부 양보"),
  );
  const highlights = s?.highlights || [];
  const comparison = s?.comparison || [];
  return `<div class="plan-overview" role="status"><div class="plan-highlights">${highlights.map((text) => `<span class="badge">${esc(text)}</span>`).join("")}</div>${planCreditSummaryHTML(plan)}${comparison.length ? `<p>${comparison.map(esc).join(" · ")}</p>` : ""}${cautions.length ? `<p class="plan-caution">${cautions.map(esc).join(" · ")}</p>` : ""}</div>`;
}
function toggleSectionLock(section) {
  const previous = structuredClone(draft);
  if (draft.pins[section.courseId] === section.id)
    delete draft.pins[section.courseId];
  else {
    if (!draft.courseIds.includes(section.courseId)) {
      if (draft.courseIds.length >= 10) {
        error("유지할 과목은 최대 10개예요. 과목 선택에서 먼저 조정해 주세요.");
        return;
      }
      draft.courseIds.push(section.courseId);
      draft.general.excludedCourseIds = draft.general.excludedCourseIds.filter(
        (id) => id !== section.courseId,
      );
    }
    draft.pins[section.courseId] = section.id;
  }
  if (!saveDraft()) {
    draft = previous;
    return;
  }
  error("");
  $("detail-dialog").close();
  paintResults();
  [...document.querySelectorAll("[data-section]")]
    .find((b) => b.dataset.section === section.id)
    ?.focus();
}
function appendLockControls() {
  const entries = Object.entries(draft.pins);
  const pending = resultRequest !== JSON.stringify(recommendationRequest());
  if (!entries.length && !pending) return;
  const bar = document.createElement("div");
  bar.className = "lock-controls";
  bar.innerHTML = `<div class="locked-courses" aria-label="잠근 수업">${entries
    .map(([cid, sid]) => {
      const c = bootstrap.catalog.find((c) => c.id === cid);
      return `<button type="button" class="locked-chip" data-unlock="${esc(cid)}" aria-label="${esc(c.name)} 잠금 해제">${esc(c.name)} · 잠금 ×</button>`;
    })
    .join(
      "",
    )}</div><div class="lock-actions"><button type="button" class="secondary" id="recommend-unlocked">${entries.length ? "잠근 수업 유지하고 다시 추천" : "바뀐 조건으로 다시 추천"}</button>${entries.length ? '<button type="button" class="quiet" id="unlock-all">잠금 모두 해제</button>' : ""}</div>`;
  const panel = document.querySelector(".result-panel");
  enhanceControls(bar);
  if (panel) panel.insertBefore(bar, panel.querySelector(".calendar-scroll"));
  else $("screen").append(bar);
  const update = () => {
    if (!saveDraft()) return;
    if (result.plans.length) paintResults();
    else {
      bar.remove();
      appendLockControls();
    }
    ($("recommend-unlocked") || $("reasons-button"))?.focus();
  };
  bar.querySelectorAll("[data-unlock]").forEach((button) =>
    button.addEventListener("click", () => {
      delete draft.pins[button.dataset.unlock];
      update();
    }),
  );
  $("unlock-all")?.addEventListener("click", () => {
    draft.pins = {};
    update();
  });
  $("recommend-unlocked").addEventListener("click", async () => {
    error("");
    try {
      await renderResults();
      $("main").focus();
    } catch (cause) {
      error(cause.message);
      if (result?.plans.length) paintResults();
      else {
        bar.remove();
        appendLockControls();
      }
    }
  });
}

function actionPayload() {
  return {
    request: JSON.parse(resultRequest),
    dataVersion: result.meta.dataVersion,
    reviewVersion:
      result.meta.reviewAnalysis?.reviewVersion ||
      result.meta.reviewAnalysis?.analysisId ||
      result.meta.reviewAnalysis?.fingerprint ||
      null,
    policyVersion: result.meta.policyVersion || null,
  };
}
function applyAction(payload, answer, expectedRequest) {
  if (expectedRequest !== JSON.stringify(recommendationRequest()))
    throw new Error("조건이 바뀌었어요. 다시 추천한 뒤 사용해 주세요.");
  checkActionResult(answer, payload, bootstrap);
  const previous = draft;
  draft = {
    ...structuredClone(draft),
    pins: payload.pins,
    preferredFreeDays: payload.preferences.preferredFreeDays || [],
    hardDays: (payload.preferences.hardFreeDays || []).length > 0,
    blockedTimes: payload.preferences.blockedTimes || [],
    earliestStart: payload.preferences.earliestStart ?? START_MINUTE,
    general: payload.general,
  };
  if (!saveDraft()) {
    draft = previous;
    return;
  }
  result = answer;
  tasteComparison = null;
  tasteUndo = null;
  resultRequest = JSON.stringify(recommendationRequest());
  planIndex = 0;
  $("detail-dialog").close();
  error("");
  paintResults();
  $("main").focus();
}
function appendRecoveryControl() {
  if (result.meta.status !== "infeasible") return;
  const button = document.createElement("button");
  button.className = "secondary btn btn-outline-primary";
  button.textContent = "가능한 조건 찾아보기";
  button.id = "find-recovery";
  document.querySelector("#screen .panel").append(button);
  button.addEventListener("click", async () => {
    if (resultRequest !== JSON.stringify(recommendationRequest())) {
      error("조건이 바뀌었어요. 먼저 다시 추천해 주세요.");
      return;
    }
    const source = resultRequest,
      body = actionPayload();
    openDialog(
      "가능한 조건 찾기",
      '<p id="action-pending" role="status">과목은 그대로 두고 조건을 비교하고 있어요.</p>',
    );
    const pending = $("action-pending");
    try {
      const value = await request("/api/journey/recovery", body);
      if (!pending.isConnected || !$("detail-dialog").open) return;
      if (!Array.isArray(value.suggestions) || value.suggestions.length > 3)
        throw new Error("조건 제안을 확인하지 못했어요.");
      for (const item of value.suggestions) {
        checkRecoveryRequest(body.request, item.request);
        checkActionResult(item.result, item.request, bootstrap);
        if (!Array.isArray(item.changes))
          throw new Error("변경 항목을 확인하지 못했어요.");
      }
      $("dialog-content").innerHTML =
        `<p class="small-note">${esc(value.message)}</p><div class="action-options">${value.suggestions.map((item, i) => `<section class="action-option"><h3>${item.changes.map(esc).join("<br>")}</h3><p>${item.result.plans[0].credits}학점 · 확인한 후보 ${item.result.plans.length}개${item.result.plans[0].shortfallCredits ? " · 목표보다 " + item.result.plans[0].shortfallCredits + "학점 부족" : ""}</p><button class="primary" data-apply-recovery="${i}">이 조건 적용</button></section>`).join("")}</div>`;
      enhanceControls($("dialog-content"));
      document.querySelectorAll("[data-apply-recovery]").forEach((control) =>
        control.addEventListener("click", () => {
          try {
            const item =
              value.suggestions[Number(control.dataset.applyRecovery)];
            checkRecoveryRequest(body.request, item.request);
            applyAction(item.request, item.result, source);
          } catch (cause) {
            error(cause.message);
          }
        }),
      );
    } catch (cause) {
      if (pending.isConnected && $("detail-dialog").open)
        pending.textContent = cause.message;
    }
  });
}
async function openElectiveReplacement(plan, section) {
  if (resultRequest !== JSON.stringify(recommendationRequest())) {
    error("잠금이나 조건을 바꿨다면 먼저 다시 추천해 주세요.");
    return;
  }
  const source = resultRequest,
    body = { ...actionPayload(), planId: plan.id, courseId: section.courseId };
  openDialog(
    "교양 하나 바꾸기",
    '<p id="action-pending" role="status">다른 수업을 유지하는 교양을 찾고 있어요.</p>',
  );
  const pending = $("action-pending");
  try {
    const value = await request("/api/journey/replace-elective", body);
    if (!pending.isConnected || !$("detail-dialog").open) return;
    if (value.status === "not-found") {
      pending.textContent = value.message;
      return;
    }
    checkActionResult(value.result, value.request, bootstrap);
    for (const next of value.result.plans)
      checkReplacement(
        body.request,
        value.request,
        plan,
        next,
        section.courseId,
      );
    $("dialog-content").innerHTML =
      `<p class="small-note">${esc(value.message)}</p><div class="action-options">${value.result.plans
        .map((next, i) => {
          const replacement = next.sections.find(
            (s) => !plan.sections.some((old) => old.id === s.id),
          );
          return `<section class="action-option"><h3>${esc(replacement.courseName)}</h3><p>${replacement.credits}학점 · ${esc(replacement.professor)}</p><p>${replacement.meetings
            .map((m) => days[m.day] + " " + time(m.start) + "–" + time(m.end))
            .map(esc)
            .join(
              "<br>",
            )}</p><button class="primary" data-apply-replacement="${i}">이 교양으로 교체</button></section>`;
        })
        .join("")}</div>`;
    enhanceControls($("dialog-content"));
    document.querySelectorAll("[data-apply-replacement]").forEach((control) =>
      control.addEventListener("click", () => {
        try {
          const next =
            value.result.plans[Number(control.dataset.applyReplacement)];
          checkReplacement(
            body.request,
            value.request,
            plan,
            next,
            section.courseId,
          );
          applyAction(
            value.request,
            { ...value.result, plans: [next] },
            source,
          );
        } catch (cause) {
          error(cause.message);
        }
      }),
    );
  } catch (cause) {
    if (pending.isConnected && $("detail-dialog").open)
      pending.textContent = cause.message;
  }
}
async function undoTaste() {
  if (
    busy ||
    !tasteUndo ||
    resultRequest !== JSON.stringify(recommendationRequest())
  )
    return;
  const snapshot = tasteUndo;
  const source = resultRequest;
  const controls = [...$("screen").querySelectorAll("button, input, select")];
  const disabled = controls.map((c) => c.disabled);
  controls.forEach((c) => {
    c.disabled = true;
  });
  busy = true;
  $("taste-compare-status").textContent =
    "이전 조건과 시간표가 지금도 유효한지 확인하고 있어요.";
  try {
    const payload = JSON.parse(snapshot.resultRequest);
    const oldPlan = snapshot.result.plans[snapshot.planIndex];
    let nextBootstrap = bootstrap,
      nextResult,
      nextIndex = snapshot.planIndex,
      refreshed = false;
    try {
      const witness = await request("/api/journey/undo-taste", {
        request: payload,
        planId: oldPlan.id,
        dataVersion: snapshot.result.meta.dataVersion,
        reviewVersion:
          snapshot.result.meta.reviewAnalysis?.reviewVersion ||
          snapshot.result.meta.reviewAnalysis?.analysisId ||
          snapshot.result.meta.reviewAnalysis?.fingerprint ||
          null,
        policyVersion: snapshot.result.meta.policyVersion || null,
      });
      if (
        witness.plan?.id !== oldPlan.id ||
        !validComparisonMetrics(witness.plan)
      )
        throw new Error(
          "이전 시간표 검증 응답을 확인하지 못했어요. 현재 결과를 유지했어요.",
        );
      checkActionResult(
        { plans: [witness.plan], meta: witness.meta },
        payload,
        bootstrap,
      );
      if (
        stable(witness.plan.metrics) !== stable(oldPlan.metrics) ||
        witness.meta.recommendationVersion !==
          snapshot.result.meta.recommendationVersion
      ) {
        const changed = new Error("추천 계산 기준이 바뀌었어요.");
        changed.status = 409;
        changed.code = "plan_changed";
        throw changed;
      }
      // A one-plan witness validates feasibility; its self-comparison and search
      // metadata do not describe the original A/B/C ranking being restored.
      nextResult = structuredClone(snapshot.result);
    } catch (cause) {
      if (
        cause.status !== 409 ||
        !["catalog_changed", "plan_changed"].includes(cause.code)
      )
        throw cause;
      nextBootstrap = await request("/api/journey/bootstrap");
      payload.analyzer = nextBootstrap.analyzer;
      nextResult = await request("/api/journey/recommend", payload);
      checkActionResult(nextResult, payload, nextBootstrap);
      if (!nextResult.plans.every(validComparisonMetrics))
        throw new Error(
          "새 점수 응답을 확인하지 못했어요. 현재 결과를 유지했어요.",
        );
      nextIndex = Math.max(
        0,
        nextResult.plans.findIndex((p) => p.id === oldPlan.id),
      );
      refreshed = true;
    }
    if (source !== resultRequest || tasteUndo !== snapshot)
      throw new Error("조건이 바뀌었어요. 현재 결과를 유지했어요.");
    const previous = draft;
    draft = {
      ...structuredClone(snapshot.draft),
      dataVersion: nextBootstrap.dataVersion,
    };
    if (!saveDraft()) {
      draft = previous;
      $("taste-compare-status").textContent =
        "임시 저장에 실패해 현재 취향과 시간표를 유지했어요. 저장 설정을 확인한 뒤 다시 시도해 주세요.";
      return;
    }
    bootstrap = nextBootstrap;
    result = nextResult;
    planIndex = nextIndex;
    resultRequest = JSON.stringify(recommendationRequest());
    tasteUndo = null;
    tasteComparison = null;
    error("");
    paintResults();
    $("taste-compare-status").textContent = refreshed
      ? "이전 취향을 복원하고 변경된 최신 자료로 다시 계산했어요. 시간표 구성은 달라질 수 있어요."
      : "이전 취향과 선택했던 시간표로 되돌렸어요.";
    $("main").focus();
  } catch (cause) {
    $("taste-compare-status").textContent = cause.message;
  } finally {
    busy = false;
    controls.forEach((c, i) => {
      if (c.isConnected) c.disabled = disabled[i];
    });
  }
}
function attachTasteComparison(plan) {
  const form = $("taste-compare-form");
  $("compare-feature").value = comparisonFeature;
  const pending = resultRequest !== JSON.stringify(recommendationRequest());
  const sync = () => {
    const key = $("compare-feature").value;
    const target = draft.targets[key];
    $("compare-level").innerHTML = [0.15, 0.5, 0.85, null]
      .map(
        (value, i) =>
          `<option value="${value ?? "any"}">${esc(i === 3 ? "상관없음" : features[key][2][i])}</option>`,
      )
      .join("");
    $("compare-level").value = String(target.value ?? "any");
    $("compare-important").checked = target.weight > 1;
    $("compare-important").disabled = target.value === null || pending;
  };
  sync();
  $("compare-feature").addEventListener("change", () => {
    comparisonFeature = $("compare-feature").value;
    sync();
  });
  $("compare-level").addEventListener("change", () => {
    $("compare-important").disabled = $("compare-level").value === "any";
    if ($("compare-important").disabled) $("compare-important").checked = false;
  });
  if (pending) {
    [...form.elements].forEach((c) => {
      c.disabled = true;
    });
    $("taste-compare-status").textContent =
      "잠금 등 조건 변경을 먼저 다시 추천한 뒤 비교해 주세요.";
  }
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (busy || pending) return;
    const feature = $("compare-feature").value;
    const value =
      $("compare-level").value === "any"
        ? null
        : Number($("compare-level").value);
    const important = value !== null && $("compare-important").checked;
    const target = { value, weight: value === null ? 0 : important ? 3 : 1 };
    const current = JSON.parse(resultRequest).preferences.targets[feature];
    if (current?.value === target.value && current?.weight === target.weight) {
      $("taste-compare-status").textContent =
        "현재와 같은 취향이에요. 수준이나 중요도를 바꿔 주세요.";
      return;
    }
    const source = resultRequest;
    const oldDraft = structuredClone(draft);
    const controls = [...$("screen").querySelectorAll("button, input, select")];
    const disabled = controls.map((c) => c.disabled);
    controls.forEach((c) => {
      c.disabled = true;
    });
    busy = true;
    $("taste-compare-status").textContent =
      "같은 시간·학점 조건으로 다시 추천하고 이전 조합도 재평가하고 있어요.";
    try {
      const answer = await request("/api/journey/compare-taste", {
        ...actionPayload(),
        planId: plan.id,
        feature,
        value,
        important,
      });
      const expected = JSON.parse(source);
      expected.preferences.targets[feature] = target;
      if (
        source !== resultRequest ||
        !answer.sameConditions ||
        stable(answer.request) !== stable(expected) ||
        answer.before?.id !== plan.id ||
        answer.beforeReevaluated?.id !== plan.id
      )
        throw new Error(
          "비교할 조건이 바뀌었어요. 현재 조건으로 다시 추천해 주세요.",
        );
      checkActionResult(answer.result, answer.request, bootstrap);
      if (
        !validComparisonMetrics(answer.beforeReevaluated) ||
        !answer.result.plans.every(validComparisonMetrics)
      )
        throw new Error(
          "비교 점수 응답을 확인하지 못했어요. 기존 조건과 시간표는 유지했어요. 다시 시도해 주세요.",
        );
      if (!answer.result.plans.length)
        throw new Error(
          "이번 탐색에서 새 조합을 찾지 못했어요. 이전 결과와 취향을 유지했어요. 다시 시도해 주세요.",
        );
      draft.targets[feature] = { value, weight: important ? 3 : 1 };
      if (!saveDraft()) {
        draft = oldDraft;
        $("taste-compare-status").textContent =
          "임시 저장에 실패해 기존 취향과 시간표를 유지했어요. 저장 설정을 확인한 뒤 다시 시도해 주세요.";
        return;
      }
      tasteComparison = {
        before: answer.before,
        beforeReevaluated: answer.beforeReevaluated,
        label: features[feature][0],
        changeLabel:
          (current?.value == null
            ? "상관없음"
            : features[feature][2][[0.15, 0.5, 0.85].indexOf(current.value)]) +
          (current?.weight > 1 ? " · ★" : "") +
          " → " +
          (value === null
            ? "상관없음"
            : features[feature][2][[0.15, 0.5, 0.85].indexOf(value)]) +
          (important ? " · ★ 중요" : ""),
      };
      tasteUndo = {
        draft: oldDraft,
        result: structuredClone(result),
        resultRequest,
        planIndex,
      };
      result = answer.result;
      resultRequest = JSON.stringify(recommendationRequest());
      planIndex = 0;
      error("");
      paintResults();
      $("taste-delta-title").setAttribute("tabindex", "-1");
      $("taste-delta-title").focus();
    } catch (cause) {
      $("taste-compare-status").textContent = cause.message;
    } finally {
      busy = false;
      controls.forEach((c, i) => {
        if (c.isConnected) c.disabled = disabled[i];
      });
    }
  });
}
function paintResults() {
  const bounds = calendarBounds(result.plans[planIndex]);
  const plan = result.plans[planIndex],
    m = plan.metrics;
  setScreen(
    progress() +
      intro(
        "추천 시간표",
        "같은 선택 과목으로 만든 서로 다른 절충안을 비교해 보세요.",
      ) +
      recommendationOverviewHTML(plan, planIndex) +
      `<div class="result-layout"><section class="panel result-panel"><div class="plan-tabs" role="group" aria-label="추천 시간표 선택">${result.plans.map((p, i) => `<button data-plan="${i}" aria-pressed="${i === planIndex}">${planLetter(p)}안 · ${esc(p.title)}</button>`).join("")}</div>${planOverview(plan)}<div class="calendar-scroll" tabindex="0" role="region" aria-label="주간 시간표"><div class="calendar"><div class="week-head"><span></span>${days.map((d) => `<span>${d}</span>`).join("")}</div><div class="week-body" style="height:${bounds.hours * (510 / 9)}px;--hour-step:${100 / bounds.hours}%"><div class="time-column">${bounds.ticks.map((hour, i) => `<span style="top:${(i / bounds.hours) * 100}%">${hour}:00</span>`).join("")}</div>${days.map((day, d) => `<div class="day-column">${plan.sections.flatMap((s, i) => s.meetings.filter((meeting) => meeting.day === d).map((meeting) => `<button class="event color-${i % 5}" data-section="${esc(s.id)}" style="top:${((meeting.start - bounds.start) / bounds.span) * 100}%;height:${((meeting.end - meeting.start) / bounds.span) * 100}%" aria-label="${esc(s.courseName)} ${day} ${time(meeting.start)}부터 ${time(meeting.end)} 상세"><strong>${esc(s.courseName)}</strong><small>${esc(s.professor)} · ${esc(s.division)}분반</small><small>${time(meeting.start)}–${time(meeting.end)}</small></button>`)).join("")}</div>`).join("")}</div></div></div><p class="result-note">${esc(result.meta.fewerPlansReason || "시간표의 수업을 누르면 상세 정보를 볼 수 있어요.")}</p></section><aside class="panel result-summary row g-3"><div class="col-12 col-md-4"><div class="result-stat"><span>등교</span><strong>주 ${m.days}일</strong></div><div class="result-stat"><span>공강</span><strong>${m.freeDays.map((d) => days[d]).join("·") || "없음"}</strong></div><div class="result-stat"><span>수업 사이 빈 시간</span><strong>${m.gapMinutes}분</strong></div></div><div class="col-12 col-md-8"><button class="primary" id="reasons-button">이 시간표가 나온 이유</button><button class="secondary" id="save-timetable">이 시간표 저장</button><button class="secondary" id="export-png">시간표 이미지 저장 ↓</button><button class="quiet" id="open-saved">저장한 시간표·조건</button><a class="secondary" href="/basics.html">조건 다시 고르기</a><p class="small-note">${esc(sourceCaption())}<br>${esc(result.meta.privateReviewPilot ? result.meta.warning : result.meta.sample ? "실제 학교 과목 추천은 연결 준비 중" : result.meta.warning)}</p></div></aside></div>${!plan.summary && plan.warnings.length ? `<p class="result-note">${plan.warnings.map(esc).join("<br>")}</p>` : ""}`,
  );
  document
    .querySelector(".result-layout")
    .insertAdjacentHTML(
      "beforebegin",
      tasteEditorHTML(features, draft.targets) +
        tasteDeltaHTML(tasteComparison, plan),
    );
  document
    .querySelector(".result-layout")
    .insertAdjacentHTML(
      "afterend",
      planComparisonHTML(result.plans, planIndex),
    );
  attachTasteComparison(plan);
  $("clear-taste-comparison")?.addEventListener("click", () => {
    tasteComparison = null;
    tasteUndo = null;
    paintResults();
  });
  if (tasteUndo && $("clear-taste-comparison")) {
    const undo = document.createElement("button");
    undo.type = "button";
    undo.className = "secondary";
    undo.id = "undo-taste";
    undo.textContent = "이전 취향·시간표로 되돌리기";
    undo.disabled = resultRequest !== JSON.stringify(recommendationRequest());
    undo.addEventListener("click", undoTaste);
    $("clear-taste-comparison").before(undo);
  }
  document.querySelectorAll("[data-compare-plan]").forEach((button) => {
    button.disabled = !planMatchesPins(
      result.plans[Number(button.dataset.comparePlan)],
      draft.pins,
    );
    button.addEventListener("click", () => {
      planIndex = Number(button.dataset.comparePlan);
      paintResults();
      $("main").focus();
    });
  });
  document.querySelectorAll("[data-plan-evidence]").forEach((button) => {
    button.addEventListener("click", () => {
      const evidencePlan = result.plans[Number(button.dataset.planEvidence)];
      openDialog(
        `${planLetter(evidencePlan)}안 취향 근거`,
        planEvidenceHTML(evidencePlan, draft.general.fields),
      );
      const sections = new Map(
        evidencePlan.sections.map((section) => [section.id, section]),
      );
      $("dialog-content")
        .querySelectorAll("[data-plan-evidence-course]")
        .forEach((container) => {
          attachReviewEvidence(
            sections.get(container.dataset.planEvidenceCourse),
            container,
          );
        });
    });
  });
  if (tasteComparison) {
    const changed = new Set(
      changedSections(tasteComparison.beforeReevaluated, plan)
        .filter((c) => c.after)
        .map((c) => c.after.id),
    );
    document.querySelectorAll("[data-section]").forEach((button) => {
      if (!changed.has(button.dataset.section)) return;
      button.classList.add("event-changed");
      button.setAttribute(
        "aria-label",
        button.getAttribute("aria-label") + " · 취향 변경 후 달라진 수업",
      );
    });
  }
  document.querySelectorAll("[data-plan]").forEach((button) => {
    button.disabled = !planMatchesPins(
      result.plans[Number(button.dataset.plan)],
      draft.pins,
    );
    button.addEventListener("click", () => {
      planIndex = Number(button.dataset.plan);
      paintResults();
    });
  });
  appendLockControls();
  const note = document.querySelector(".result-panel > .result-note");
  if (note)
    note.textContent =
      (result.meta.fewerPlansReason ? result.meta.fewerPlansReason + " " : "") +
      "수업을 눌러 상세 확인·잠금";
  document.querySelectorAll("[data-section]").forEach((button) =>
    button.addEventListener("click", () => {
      const section = plan.sections.find(
        (s) => s.id === button.dataset.section,
      );
      const locked = draft.pins[section.courseId] === section.id;
      const control = document.createElement("button");
      control.type = "button";
      control.className = "secondary btn btn-outline-primary";
      control.id = "toggle-section-lock";
      control.setAttribute("aria-pressed", String(locked));
      control.textContent = locked
        ? "이 수업 잠금 해제"
        : "이 수업 유지하기 · 잠금";
      control.addEventListener("click", () => toggleSectionLock(section));
      openDialog(
        section.courseName,
        `<p>${esc(section.professor)} · ${esc(section.division)}분반 · ${section.credits}학점 · ${esc(section.category)}</p><p>${section.meetings.map((m) => days[m.day] + " " + time(m.start) + "–" + time(m.end)).join("<br>")}</p><p class="small-note">${plan.addedCourseIds.includes(section.courseId) ? "자동 추가한 교양" : "직접 선택한 과목"} · ${result.meta.privateReviewPilot ? "연동 검수용 임시 시간·학점" : result.meta.sample ? "가상 강의" : "검수 자료"} / 강의실 미확인</p><table class="detail-table"><thead><tr><th>선택 항목</th><th>강의평 추정</th><th>근거 상태</th></tr></thead><tbody>${section.matches.map((match) => `<tr><td>${esc(match.label)}</td><td>${match.actual === null ? (match.support > 0 ? "평가 상반" : "정보 부족") : esc(features[match.feature]?.[2][match.actual < 0.34 ? 0 : match.actual < 0.67 ? 1 : 2] || "미확인")}</td><td>${match.actual === null ? (match.support > 0 ? "상반된 평가로 판단 보류" : "해당 항목 근거 없음") : esc(sourceCaption())}</td></tr>`).join("")}</tbody></table>`,
      );
      $("dialog-content").prepend(control);
      attachReviewEvidence(section);
      if (
        plan.addedCourseIds.includes(section.courseId) &&
        !draft.courseIds.includes(section.courseId)
      ) {
        const message = document.createElement("p");
        message.className = "small-note";
        message.textContent = "이 교양을 잠그면 선택 과목으로 유지해요.";
        control.after(message);
        const replace = document.createElement("button");
        replace.type = "button";
        replace.className = "secondary btn btn-outline-primary";
        replace.id = "replace-elective";
        replace.textContent = "이 교양만 다른 수업으로";
        replace.disabled =
          resultRequest !== JSON.stringify(recommendationRequest());
        replace.addEventListener("click", () =>
          openElectiveReplacement(plan, section),
        );
        message.after(replace);
      }
    }),
  );
  $("reasons-button").addEventListener("click", () =>
    openDialog(
      "이 시간표가 만들어진 이유",
      `<p>직접 선택한 과목을 유지하면서 시간 충돌과 목표 학점을 검사했어요.</p><div class="reason-block"><h3>생활 시간</h3><p>주 ${m.days}일 등교 · ${m.freeDays.map((d) => days[d]).join("·") || "공강 없음"}${m.freeDays.length ? " 공강" : ""}<br>첫 수업 ${time(m.earliestStart)} · 마지막 수업 ${time(m.latestEnd)}</p></div><div class="reason-block"><h3>수업 취향</h3><p>${esc(tasteExplanation(plan))}</p>${(
        plan.summary?.compromises || []
      )
        .filter((text) => text.endsWith("선호는 일부 양보"))
        .map((text) => `<p>${esc(text)}</p>`)
        .join(
          "",
        )}${plan.tradeoffs.map((text) => `<p>${esc(text)}</p>`).join("")}</div><div class="reason-block"><h3>자동 추가한 교양</h3>${generalReasonHTML(plan, draft.general.fields)}${(plan.graduationProgress || []).map((a) => `<p>${esc(a.name)}: 부족 ${a.remainingCredits}학점 중 이번 조합 ${a.coveredCredits}학점 반영</p>`).join("")}</div>${plan.shortfallCredits ? `<p class="small-note">목표보다 ${esc(plan.shortfallCredits)}학점 부족해요.</p>` : ""}`,
    ),
  );
  $("reasons-button").addEventListener("click", () => {
    $("dialog-content").insertAdjacentHTML(
      "beforeend",
      scoreExplanationHTML(plan),
    );
    const area = plan.graduationAreaProgress;
    if (
      !area ||
      ![area.completedCount, area.requiredCount, area.remainingCount].every(
        Number.isInteger,
      ) ||
      !Array.isArray(area.newAreas)
    )
      return;
    const note = document.createElement("p");
    note.className = "small-note";
    note.textContent = `교양 영역 · 기존 ${area.completedCount}개 + 이번 새 영역 ${area.newAreas.length}개 · 목표 ${area.requiredCount}개 · 검수된 이수 자료 기준`;
    $("dialog-content").append(note);
  });
  $("export-png").addEventListener("click", () => exportPNG(plan));
  $("save-timetable").addEventListener("click", () => showSave(plan));
  if (result.meta.feedbackReceipt) {
    const feedback = document.createElement("a");
    feedback.id = "plan-feedback";
    feedback.className = "secondary";
    feedback.textContent = "이 시간표 피드백";
    feedback.href = `/improvements.html?receipt=${encodeURIComponent(result.meta.feedbackReceipt)}&plan=${encodeURIComponent(plan.id)}#feedback-edit`;
    $("save-timetable").after(feedback);
  }

  $("save-timetable").disabled =
    resultRequest !== JSON.stringify(recommendationRequest());
  $("open-saved").addEventListener("click", openSaved);
  document.querySelectorAll("[data-section]").forEach((button) => {
    const s = plan.sections.find((s) => s.id === button.dataset.section);
    if (draft.pins[s.courseId] === s.id) {
      button.classList.add("event-locked");
      button.setAttribute(
        "aria-label",
        button.getAttribute("aria-label") + " · 잠긴 수업",
      );
    }
  });
}
function exportPNG(plan) {
  const bounds = calendarBounds(plan);
  const canvas = document.createElement("canvas");
  canvas.width = 1400;
  canvas.height = 335 + bounds.hours * 85;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#f0fafb";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.fillStyle = "#153e52";
  ctx.font = "bold 42px Malgun Gothic, sans-serif";
  ctx.fillText("SSU-TIME " + planLetter(plan) + "안", 65, 85);
  ctx.font = "22px Malgun Gothic, sans-serif";
  ctx.fillText(
    `${plan.title} · ${plan.credits}학점 · ${result.meta.privateReviewPilot ? "제공 강의평 검수" : result.meta.sample ? "예제" : "검수 자료"} 기반`,
    65,
    128,
  );
  const left = 110,
    top = 205,
    width = 1220,
    height = bounds.hours * 85,
    col = width / 5;
  ctx.fillStyle = "white";
  ctx.fillRect(left, top, width, height);
  ctx.strokeStyle = "#dbecef";
  ctx.lineWidth = 1;
  ctx.font = "20px Malgun Gothic, sans-serif";
  ctx.fillStyle = "#466b79";
  days.forEach((day, i) =>
    ctx.fillText(day, left + i * col + col / 2 - 10, top - 25),
  );
  for (let i = 0; i <= bounds.hours; i++) {
    const y = top + (i / bounds.hours) * height;
    ctx.beginPath();
    ctx.moveTo(left, y);
    ctx.lineTo(left + width, y);
    ctx.stroke();
    ctx.fillText(9 + i + ":00", 30, y + 8);
  }
  for (let i = 0; i <= 5; i++) {
    ctx.beginPath();
    ctx.moveTo(left + i * col, top);
    ctx.lineTo(left + i * col, top + height);
    ctx.stroke();
  }
  const colors = ["#d4f0eb", "#f5eac7", "#dce4fa", "#efdff4", "#d6eff9"];
  plan.sections.forEach((section, i) =>
    section.meetings.forEach((meeting) => {
      const x = left + meeting.day * col + 7,
        y = top + ((meeting.start - bounds.start) / bounds.span) * height + 3,
        h = ((meeting.end - meeting.start) / bounds.span) * height - 6;
      ctx.fillStyle = colors[i % 5];
      ctx.fillRect(x, y, col - 14, h);
      ctx.save();
      ctx.beginPath();
      ctx.rect(x + 8, y + 5, col - 30, h - 10);
      ctx.clip();
      ctx.fillStyle = "#244858";
      ctx.font = "bold 18px Malgun Gothic, sans-serif";
      ctx.fillText(section.courseName, x + 12, y + 23, col - 35);
      ctx.font = "14px Malgun Gothic, sans-serif";
      ctx.fillText(
        section.professor + " · " + section.division + "분반",
        x + 12,
        y + 43,
        col - 35,
      );
      ctx.fillText(
        time(meeting.start) + "–" + time(meeting.end),
        x + 12,
        y + 63,
        col - 35,
      );
      ctx.fillText("강의실 미확인", x + 12, y + 83, col - 35);
      ctx.restore();
    }),
  );
  ctx.fillStyle = "#567985";
  ctx.font = "18px Malgun Gothic, sans-serif";
  ctx.fillText(
    result.meta.privateReviewPilot
      ? "제공 강의평 검수 · 시간과 학점은 웹 연동 확인용 임시 설정입니다."
      : result.meta.sample
        ? "예제 시간표 · 실제 학교 수강 가능 여부를 검증한 결과가 아닙니다."
        : "검수 자료 기반 · 학교 최종 수강 허가·자리 확보·졸업 확정은 보장하지 않습니다.",
    65,
    canvas.height - 60,
  );
  canvas.toBlob((blob) => {
    if (!blob) {
      error("이미지를 만들지 못했어요.");
      return;
    }
    const url = URL.createObjectURL(blob),
      a = document.createElement("a");
    a.href = url;
    a.download = `SSU-Time_${planLetter(plan)}안_${result.meta.privateReviewPilot ? "제공자료검수" : result.meta.sample ? "예제" : "검수자료"}.png`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }, "image/png");
}
try {
  if (page === "login") await renderLogin();
  else {
    session = await request("/api/auth/me");
    if (!session.authenticated) location.replace("/login.html");
    else {
      bootstrap = await request("/api/journey/bootstrap");
      mountSession();
      if (page === "courses") {
        draft = loadDraft(session.user.id);
        await renderCourses();
      } else if (
        (!bootstrap.ready && bootstrap.mode !== "sample") ||
        !bootstrap.catalog.length
      )
        setScreen(
          intro(
            "로그인은 확인했어요.",
            "실제 개설 강의의 추천 연결을 준비하고 있어요.",
          ) +
            `<section class="panel"><p>${esc(bootstrap.message)}</p><p class="small-note">예제 과목을 학교 과목으로 표시하지 않습니다. 새 화면 흐름은 로그인 화면의 예제 체험으로 확인할 수 있어요.</p><div class="action-row end"><button class="quiet" id="open-saved">저장한 시간표·조건</button><a class="secondary" href="/login.html">로그인 화면으로</a></div></section>`,
        );
      else {
        draft = loadDraft(session.user.id);
        if (page !== "courses" && !draft.courseIds.length)
          location.replace("/courses.html");
        else if (page === "courses") renderCourses();
        else if (page === "basics") renderBasics();
        else if (page === "needs") renderNeeds();
        else if (page === "general") renderGeneral();
        else if (page === "results") await renderResults();
      }
    }
  }
} catch (cause) {
  error(cause.message);
  if (page === "results")
    setScreen(
      intro(
        "추천을 완료하지 못했어요.",
        "조건을 확인하고 다시 시도해 주세요.",
      ) +
        `<div class="action-row"><a class="secondary" href="/general.html">교양 설정으로</a><button class="primary" id="retry-result">다시 시도</button></div>`,
    );
  $("retry-result")?.addEventListener("click", () => location.reload());
}
if (!bootstrap?.ready && page !== "courses")
  $("open-saved")?.addEventListener("click", openSaved);
document.body.dataset.ready = "true";
