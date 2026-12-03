// User journey only. Native categories, sections and diagnostics stay in the backend.
import {
  catalogPins,
  validBlockedTimes,
  timeOptions,
} from "./personal-constraints.js";
import { createNameSearch } from "./name-search.js?v=credit-20261015";
import { creditLimitNote } from "./credit-limit.js?v=credit-20261015";
const liveSchool = (b) =>
  b.mode === "usaint" && (b.schoolCatalog?.live || !b.ready);
const subjectKey = (value) =>
  value.normalize("NFKC").replace(/\s+/g, "").toLocaleLowerCase();

export const subjectCategoryMatches = (course, kind) =>
  kind === "required"
    ? course.category === "교양필수"
    : course.category.startsWith("전공");

export function requiredGroupSelected(course, selectedIds, catalog) {
  return Boolean(
    course.requiredGroup &&
    catalog.some(
      (other) =>
        other.id !== course.id &&
        selectedIds.includes(other.id) &&
        other.requiredGroup === course.requiredGroup,
    ),
  );
}

function academicCreditCaption(b) {
  const info = b.academicPlanning;
  if (!info) return "";
  const parts = [];
  if (Number.isFinite(info.totalRemainingCredits))
    parts.push(`총학점 ${info.totalRemainingCredits}`);
  for (const row of info.creditRequirements || []) {
    if (
      ["전공필수", "전공기초", "교양필수", "교양선택"].includes(row.name) &&
      Number.isFinite(row.remainingCredits)
    )
      parts.push(`${row.name} ${row.remainingCredits}`);
  }
  return parts.length
    ? `<p class="small-note">졸업사정 부족 학점 · ${parts.join(" · ")}<br>영역·채플 등 비학점 요건은 별도 확인</p>`
    : "";
}

function schoolRecordCard(bootstrap, esc, catalogPending, studentId) {
  if (bootstrap.mode !== "usaint") return "";
  const { name, department, grade } = bootstrap.student;
  const { earnedCredits, schoolCreditLimit, completedCourseNames } =
    bootstrap.schoolRecord || {};
  const gradeLabel = grade && (/^\d+$/.test(grade) ? `${grade}학년` : grade);
  const identity = [
    name && `<strong>${esc(name)}</strong>`,
    studentId && `학번 ${esc(studentId)}`,
  ].filter(Boolean).join(" · ");
  const studentLabel = [department, gradeLabel].filter(Boolean).map(esc).join(" · ");
  return `<section class="school-record panel" aria-labelledby="school-record-title">
    <div class="school-record-head">
      <div>
        <h2 id="school-record-title">유세인트 로그인 완료</h2>
        ${identity ? `<p>${identity}</p>` : ""}
        ${studentLabel ? `<p>${studentLabel}</p>` : ""}
      </div>
      <button class="secondary" type="button" id="open-saved"${catalogPending ? " disabled" : ""}>저장한 시간표·조건</button>
    </div>
    ${Number.isFinite(earnedCredits) || Number.isFinite(schoolCreditLimit) ? `<div class="school-record-credits">
      ${Number.isFinite(earnedCredits) ? `<span>누적 취득 <strong>${earnedCredits}학점</strong></span>` : ""}
      ${Number.isFinite(schoolCreditLimit) ? `<span>학교 조회 수강 한도 <strong>${schoolCreditLimit}학점</strong></span>` : ""}
    </div>` : ""}
    ${Array.isArray(completedCourseNames) && completedCourseNames.length ? `<details>
      <summary>이수 과목 ${completedCourseNames.length}개 보기</summary>
      <ul>${completedCourseNames.map((name) => `<li>${esc(name)}</li>`).join("")}</ul>
    </details>` : ""}
  </section>`;
}

async function refreshCatalog(ctx, { allowRemoved = false } = {}) {
  const old = ctx.getBootstrap(),
    next = await ctx.request("/api/journey/bootstrap");
  if (next.mode !== old.mode || !Array.isArray(next.catalog))
    throw new Error("과목 정보를 다시 확인해 주세요.");
  const draft = ctx.getDraft();
  if (
    !draft.courseIds.every((id) =>
      next.catalog.some((c) => c.id === id && c.eligible),
    )
  ) {
    if (allowRemoved) {
      draft.courseIds = draft.courseIds.filter((id) =>
        next.catalog.some((c) => c.id === id && c.eligible),
      );
      ctx.error(
        "이번 학기 목록에 맞춰 과목 선택을 확인했어요. 입력 조건은 유지했습니다.",
      );
    } else {
      throw new Error(
        "선택한 과목 정보가 바뀌었어요. 과목 선택으로 돌아가 다시 확인해 주세요.",
      );
    }
  }
  draft.dataVersion = next.dataVersion;
  const pins = catalogPins(draft.pins, draft.courseIds, next.catalog);
  if (Object.keys(pins).length !== Object.keys(draft.pins).length)
    ctx.error(
      "목록이 바뀌어 사용할 수 없는 수업 잠금을 해제했어요. 다시 확인해 주세요.",
    );
  draft.pins = pins;
  draft.general.excludedCourseIds = draft.general.excludedCourseIds.filter(
    (id) => next.catalog.some((c) => c.id === id),
  );
  ctx.setBootstrap(next);
  ctx.saveDraft();
  return next;
}

export async function renderSubjectSelection(ctx, studentId) {
  const {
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
  } = ctx;
  let bootstrap = ctx.getBootstrap(),
    draft = ctx.getDraft(),
    kind = "major",
    requiredOptions = null;
  const catalogPending =
    bootstrap.mode === "usaint" &&
    (bootstrap.schoolCatalog?.termMismatch ||
      bootstrap.schoolCatalog?.stale ||
      !bootstrap.catalog.some((c) => c.category.startsWith("전공")));
  setScreen(
    progress() +
      intro("과목 선택", "듣고 싶은 전공 과목을 검색해 주세요.") +
      schoolRecordCard(bootstrap, esc, catalogPending, studentId) +
      (bootstrap.academicWarnings?.length
        ? `<p class="small-note" role="alert">${bootstrap.academicWarnings.map(esc).join(" ")}</p>`
        : "") +
      `<section class="subject-picker"><div class="subject-modes" role="group" aria-label="과목 종류"><button class="mode-chip" type="button" data-subject-kind="major" aria-pressed="true">전공</button><button class="mode-chip" type="button" data-subject-kind="required" aria-pressed="false">교양필수</button></div><div class="required-scope" id="required-controls" hidden><label for="required-scope">교양필수 분야</label><select id="required-scope"><option value="">분야를 선택해 주세요</option></select><button type="button" class="quiet" id="retry-required" hidden>다시 불러오기</button></div><label class="visually-hidden" for="course-search">과목 이름 검색</label><div class="subject-search"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/></svg><input id="course-search" type="search" placeholder="과목 이름을 입력하세요" maxlength="80" autocomplete="off" aria-controls="course-list" /><button class="search-clear" id="clear-course-search" type="button" aria-label="검색어 지우기" hidden>×</button></div><div class="subject-results" id="course-list" aria-label="과목 검색 결과" hidden></div><p class="search-status" id="course-status" role="status"></p><div class="selected-subjects"><div class="selected-heading"><h2>선택한 과목</h2><span><span id="selected-count">0</span>과목 · <strong id="selected-credits">0학점</strong></span></div><div id="cart"></div></div><button class="primary flow-next" id="courses-next" disabled>다음 <span aria-hidden="true">→</span></button></section>`,
  );
  $("open-saved")?.addEventListener("click", openSaved);
  let timer,
    searchGeneration = 0,
    searched = new Set(),
    activeIndex = -1,
    shown = [];
  const eligible = () =>
    bootstrap.catalog.filter(
      (c) => c.eligible && subjectCategoryMatches(c, kind),
    );
  function renderCart() {
    const chosen = bootstrap.catalog.filter((c) =>
      draft.courseIds.includes(c.id),
    );
    $("cart").innerHTML = chosen.length
      ? ["전공", "교양필수", "교양선택"]
          .map((category) => {
            const group = chosen.filter((c) =>
              category === "전공"
                ? c.category.startsWith("전공")
                : c.category === category,
            );
            return group.length
              ? `<div class="subject-cart-group"><p class="subtle-label">${category}</p><div class="subject-chips">${group.map((c) => `<div class="subject-chip"><span>${esc(c.name)}</span><button data-remove="${esc(c.id)}" aria-label="${esc(c.name)} 제거">×</button></div>`).join("")}</div></div>`
              : "";
          })
          .join("")
      : '<div class="empty-selection"><span class="empty-dots" aria-hidden="true">＋</span><p>듣고 싶은 과목을 담아보세요.</p></div>';
    $("selected-count").textContent = chosen.length;
    $("selected-credits").textContent = credits() + "학점";
    $("courses-next").disabled =
      !chosen.length || credits() > (bootstrap.student.maxCredits || 30);
  }
  function renderSearch() {
    const query = $("course-search")
      .value.normalize("NFKC")
      .trim()
      .toLocaleLowerCase();
    $("clear-course-search").hidden = !query;
    activeIndex = -1;
    if (!query) {
      $("course-list").hidden = true;
      $("course-list").innerHTML = "";
      shown = [];
      return;
    }
    shown = bootstrap.catalog
      .filter(
        (c) =>
          subjectCategoryMatches(c, kind) &&
          (c.eligible || c.completionStatus === "completed"),
      )
      .filter((c) => subjectKey(c.name).includes(subjectKey(query)))
      .slice(0, 6);
    $("course-list").hidden = false;
    $("course-list").innerHTML = shown.length
      ? shown
          .map(
            (c, i) =>
              `<button class="subject-result" data-course="${esc(c.id)}" data-result-index="${i}" aria-label="${esc(c.name)} ${c.completionStatus === "completed" ? "이수 완료" : draft.courseIds.includes(c.id) ? "선택됨" : "담기"}"${!c.eligible || draft.courseIds.includes(c.id) || requiredGroupSelected(c, draft.courseIds, bootstrap.catalog) ? " disabled" : ""}><span><strong>${esc(c.name)}</strong><small>${c.credits}학점 · ${esc(c.category)}${c.completionStatus === "completed" ? " · 이수 완료" : requiredGroupSelected(c, draft.courseIds, bootstrap.catalog) ? " · 같은 분야 선택됨" : ""}</small></span><span class="result-add" aria-hidden="true">${c.completionStatus === "completed" || draft.courseIds.includes(c.id) ? "✓" : "+"}</span></button>`,
          )
          .join("")
      : '<p class="no-search-result">검색한 과목이 없어요.</p>';
  }
  function add(id) {
    if (!eligible().some((c) => c.id === id) || draft.courseIds.includes(id))
      return;
    const course = bootstrap.catalog.find((c) => c.id === id);
    if (requiredGroupSelected(course, draft.courseIds, bootstrap.catalog)) {
      error("같은 교양필수 분야는 한 과목만 담을 수 있어요.");
      return;
    }
    if (draft.courseIds.length >= 10) {
      error("과목은 최대 10개까지 담을 수 있어요.");
      return;
    }
    draft.courseIds.push(id);
    draft.general.excludedCourseIds = draft.general.excludedCourseIds.filter(
      (cid) => cid !== id,
    );
    error("");
    saveDraft();
    renderCart();
    renderSearch();
    $("course-search").focus();
  }
  $("course-list").addEventListener("click", (event) => {
    const button = event.target.closest("[data-course]");
    if (button) add(button.dataset.course);
  });
  $("cart").addEventListener("click", (event) => {
    const button = event.target.closest("[data-remove]");
    if (!button) return;
    draft.courseIds = draft.courseIds.filter(
      (id) => id !== button.dataset.remove,
    );
    delete draft.pins[button.dataset.remove];
    saveDraft();
    renderCart();
    renderSearch();
  });
  async function searchMissing(query, generation) {
    if (
      kind !== "major" ||
      !liveSchool(bootstrap) ||
      query.length < 2 ||
      searched.has(query) ||
      bootstrap.catalog.some(
        (c) =>
          subjectCategoryMatches(c, "major") &&
          (c.eligible || c.completionStatus === "completed") &&
          subjectKey(c.name).includes(subjectKey(query)),
      )
    )
      return;
    $("course-status").textContent = "이번 학기 과목을 찾고 있어요…";
    try {
      await request("/api/journey/search-subjects", { query });
      bootstrap = await refreshCatalog(ctx);
      searched.add(query);
      if (generation !== searchGeneration) return;
      $("course-status").textContent = "";
      renderCart();
      renderSearch();
    } catch (cause) {
      if (generation === searchGeneration)
        $("course-status").textContent = cause.message;
    }
  }
  $("course-search").addEventListener("input", () => {
    clearTimeout(timer);
    const generation = ++searchGeneration;
    $("course-status").textContent = "";
    renderSearch();
    const query = $("course-search")
      .value.normalize("NFKC")
      .trim()
      .toLocaleLowerCase();
    timer = setTimeout(() => searchMissing(query, generation), 450);
  });
  $("course-search").addEventListener("keydown", (event) => {
    if (event.isComposing || event.keyCode === 229) return;
    const available = shown.filter(
      (c) =>
        c.eligible &&
        !draft.courseIds.includes(c.id) &&
        !requiredGroupSelected(c, draft.courseIds, bootstrap.catalog),
    );
    if (
      (event.key === "ArrowDown" || event.key === "ArrowUp") &&
      available.length
    ) {
      event.preventDefault();
      activeIndex =
        (activeIndex +
          (event.key === "ArrowDown" ? 1 : -1) +
          available.length) %
        available.length;
      document
        .querySelectorAll("[data-course]")
        .forEach((button) =>
          button.classList.toggle(
            "keyboard-active",
            button.dataset.course === available[activeIndex].id,
          ),
        );
    } else if (event.key === "Enter" && available.length) {
      event.preventDefault();
      add(available[Math.max(0, activeIndex)].id);
    } else if (event.key === "Escape") {
      clearTimeout(timer);
      searchGeneration++;
      $("course-status").textContent = "";
      $("course-search").value = "";
      renderSearch();
    }
  });
  $("clear-course-search").addEventListener("click", () => {
    clearTimeout(timer);
    searchGeneration++;
    $("course-status").textContent = "";
    $("course-search").value = "";
    renderSearch();
    $("course-search").focus();
  });
  const picker = $("course-search");
  async function loadRequiredOptions() {
    if (!liveSchool(bootstrap) || requiredOptions) return;
    const term = bootstrap.schoolCatalog?.term;
    if (!term) return;
    $("required-scope").disabled = true;
    $("retry-required").hidden = true;
    $("course-status").textContent = "교양필수 분야를 불러오고 있어요…";
    try {
      const options = await request("/api/journey/school/options", term);
      if (!picker.isConnected) return;
      requiredOptions = options.required;
      $("required-scope").innerHTML =
        '<option value="">분야를 선택해 주세요</option>' +
        requiredOptions
          .map((name) => `<option value="${esc(name)}">${esc(name)}</option>`)
          .join("");
      if (kind === "required")
        $("course-status").textContent = requiredOptions.length
          ? "분야를 불러온 뒤 과목 이름으로 검색해 주세요."
          : "이번 학기의 교양필수 분야가 없어요.";
    } catch (cause) {
      if (picker.isConnected && kind === "required") {
        $("course-status").textContent = cause.message;
        $("retry-required").hidden = false;
      }
    } finally {
      if (picker.isConnected) $("required-scope").disabled = false;
    }
  }
  async function loadRequiredScope() {
    const option = $("required-scope").value;
    if (!option) return;
    $("required-scope").disabled = true;
    $("retry-required").hidden = true;
    $("course-status").textContent = "교양필수 과목을 불러오고 있어요…";
    try {
      await request("/api/journey/prepare-required", { option });
      if (!picker.isConnected) return;
      bootstrap = await refreshCatalog(ctx);
      if (!picker.isConnected) return;
      if (kind === "required")
        $("course-status").textContent = "과목 이름으로 검색해 담아 주세요.";
      renderCart();
      renderSearch();
    } catch (cause) {
      if (picker.isConnected && kind === "required") {
        $("course-status").textContent = cause.message;
        $("retry-required").hidden = false;
      }
    } finally {
      if (picker.isConnected) $("required-scope").disabled = false;
    }
  }
  $("required-scope").addEventListener("change", loadRequiredScope);
  $("retry-required").addEventListener("click", () =>
    requiredOptions ? loadRequiredScope() : loadRequiredOptions(),
  );
  document.querySelectorAll("[data-subject-kind]").forEach((button) =>
    button.addEventListener("click", async () => {
      if (kind === button.dataset.subjectKind) return;
      kind = button.dataset.subjectKind;
      clearTimeout(timer);
      searchGeneration++;
      picker.value = "";
      $("course-status").textContent = "";
      document
        .querySelectorAll("[data-subject-kind]")
        .forEach((item) =>
          item.setAttribute("aria-pressed", String(item === button)),
        );
      $("required-controls").hidden =
        kind !== "required" || !liveSchool(bootstrap);
      document
        .querySelector(".page-intro p")
        ?.replaceChildren(
          document.createTextNode(
            kind === "required"
              ? "이번 학기에 들을 교양필수를 직접 담아 주세요."
              : "듣고 싶은 전공 과목을 검색해 주세요.",
          ),
        );
      renderSearch();
      if (kind === "required") await loadRequiredOptions();
    }),
  );
  $("courses-next").addEventListener("click", () => {
    draft.goalCredits = Math.max(
      Math.ceil(credits()),
      Math.min(draft.goalCredits, bootstrap.student.maxCredits || 30),
    );
    go("basics");
  });
  renderCart();
  if (catalogPending) {
    const prepare = async () => {
      $("course-search").disabled = true;
      $("course-status").textContent = "과목을 준비하고 있어요…";
      try {
        await request("/api/journey/prepare-major", {});
        bootstrap = await refreshCatalog(ctx, { allowRemoved: true });
        draft = ctx.getDraft();
        $("open-saved").disabled = false;
        $("course-status").textContent = "";
        renderCart();
        renderSearch();
      } catch (cause) {
        $("course-status").textContent = cause.message;
        const button = document.createElement("button");
        button.type = "button";
        button.className = "quiet";
        button.textContent = "다시 시도";
        button.addEventListener("click", prepare, { once: true });
        $("course-status").append(button);
      } finally {
        $("course-search").disabled = false;
      }
    };
    await prepare();
  }
}

function renderPersonalSchedule(ctx) {
  const { $, days, saveDraft, error, enhanceControls } = ctx;
  const draft = ctx.getDraft();
  const container = document.createElement("fieldset");
  container.className = "flow-row personal-schedule";
  container.innerHTML = `<legend>내 일정</legend><label class="first-class-limit" for="earliest-start">첫 수업은 <select id="earliest-start">${timeOptions(draft.earliestStart)}</select> 이후</label><div id="personal-slots"></div><button type="button" class="quiet" id="add-personal-slot">+ 수업을 피할 시간</button><p class="small-note">개인 일정·첫 수업 한도는 꼭 지켜요.</p>`;
  $("basics-form").querySelector(".flow-paper").append(container);
  function paint() {
    $("personal-slots").innerHTML = draft.blockedTimes
      .map(
        (s, i) =>
          `<div class="personal-slot" data-slot="${i}"><select data-part="day" aria-label="개인 일정 ${i + 1} 요일">${days.map((d, day) => `<option value="${day}"${day === s.day ? " selected" : ""}>${d}요일</option>`).join("")}</select><select data-part="start" aria-label="개인 일정 ${i + 1} 시작">${timeOptions(s.start)}</select><span aria-hidden="true">–</span><select data-part="end" aria-label="개인 일정 ${i + 1} 종료">${timeOptions(s.end, true)}</select><button type="button" class="icon-button" data-remove-slot="${i}" aria-label="개인 일정 ${i + 1} 삭제">×</button></div>`,
      )
      .join("");
    $("add-personal-slot").disabled = draft.blockedTimes.length >= 12;
    enhanceControls(container);
  }
  const capture = () => {
    draft.earliestStart = Number($("earliest-start").value);
    draft.blockedTimes = [...container.querySelectorAll("[data-slot]")].map(
      (row) =>
        Object.fromEntries(
          ["day", "start", "end"].map((k) => [
            k,
            Number(row.querySelector(`[data-part="${k}"]`).value),
          ]),
        ),
    );
    saveDraft();
  };
  container.addEventListener("change", () => {
    capture();
    error(
      validBlockedTimes(draft.blockedTimes)
        ? ""
        : "개인 일정은 시작보다 늦게 끝나도록 골라 주세요.",
    );
  });
  $("add-personal-slot").addEventListener("click", () => {
    capture();
    if (draft.blockedTimes.length >= 12) return;
    draft.blockedTimes.push({ day: 0, start: 1080, end: 1260 });
    saveDraft();
    paint();
    container.querySelector("[data-slot]:last-child select").focus();
  });
  $("personal-slots").addEventListener("click", (event) => {
    const button = event.target.closest("[data-remove-slot]");
    if (!button) return;
    capture();
    draft.blockedTimes.splice(Number(button.dataset.removeSlot), 1);
    saveDraft();
    paint();
    error(
      validBlockedTimes(draft.blockedTimes)
        ? ""
        : "개인 일정의 시작·종료를 확인해 주세요.",
    );
    $("add-personal-slot").focus();
  });
  paint();
}

export function renderTimePreferences(ctx) {
  const {
    $,
    progress,
    intro,
    setScreen,
    choice,
    days,
    credits,
    saveDraft,
    go,
    request,
    error,
  } = ctx;
  const draft = ctx.getDraft(),
    b = ctx.getBootstrap();
  const limit = b.academicPlanning?.limit;
  let savedLimitValue = limit?.userLimit ?? null;
  const limitControl =
    liveSchool(b) && limit
      ? limit.kind === "school-profile"
        ? '<p class="small-note">학교 조회 한도 ' +
          limit.schoolLimit +
          "학점</p>"
        : '<div class="goal-row"><label for="academic-limit">확인한 수강 한도</label><div><input id="academic-limit" type="number" min="1" max="30" value="' +
          (limit.userLimit ?? "") +
          '" placeholder="—" aria-describedby="limit-note" /><span>학점</span></div></div><div id="limit-note">' +
          creditLimitNote(limit) +
          "</div>"
      : "";
  const radios = (name, items, value) =>
    items.map(([v, label]) => choice(name, v, label, v === value)).join("");
  setScreen(
    progress() +
      intro("니즈 입력", "이번 학기, 나의 생활 패턴은?") +
      `<form id="basics-form" novalidate><div class="flow-paper"><div class="goal-row"><label for="goal-credits">목표 학점</label><div><input id="goal-credits" type="number" min="${Math.ceil(credits())}" max="${b.student.maxCredits || 30}" value="${draft.goalCredits}" required /><span>학점</span></div></div>${limitControl}<fieldset class="flow-row"><legend>선호 시간대</legend><div class="choices">${radios(
        "time-mode",
        [
          ["early", "아침형"],
          ["late", "저녁형"],
          ["any", "상관없음"],
        ],
        draft.timeMode,
      )}</div></fieldset><fieldset class="flow-row"><legend>등교 패턴</legend><div class="choices">${radios(
        "distribution",
        [
          ["compact", "몰아서 듣기"],
          ["spread", "나눠서 듣기"],
          ["any", "상관없음"],
        ],
        draft.distribution,
      )}</div></fieldset><fieldset class="flow-row"><legend>원하는 공강</legend><div class="choices day-choices">${days.map((d, i) => choice("free-day", i, d, draft.preferredFreeDays.includes(i), "checkbox")).join("")}</div><label class="check-row compact-check"><input id="hard-days" type="checkbox"${draft.hardDays ? " checked" : ""} />이 공강은 꼭 지키기</label></fieldset></div><div class="flow-actions"><button type="button" class="quiet" id="basics-back">← 과목 선택</button><button class="primary">수업 취향 고르기 →</button></div></form>`,
  );
  renderPersonalSchedule(ctx);
  function capture() {
    draft.goalCredits = Number($("goal-credits").value);
    draft.timeMode = document.querySelector('[name="time-mode"]:checked').value;
    draft.distribution = document.querySelector(
      '[name="distribution"]:checked',
    ).value;
    draft.preferredFreeDays = [
      ...document.querySelectorAll('[name="free-day"]:checked'),
    ].map((i) => Number(i.value));
    draft.hardDays = $("hard-days").checked;
    saveDraft();
  }
  $("basics-form").addEventListener("change", capture);
  $("basics-back").addEventListener("click", () => {
    capture();
    go("courses");
  });
  $("basics-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    capture();
    if (!validBlockedTimes(draft.blockedTimes)) {
      error("개인 일정은 시작보다 늦게 끝나도록 골라 주세요.");
      return;
    }
    const field = $("academic-limit");
    if (field && !field.checkValidity()) {
      field.reportValidity();
      return;
    }
    if (field) {
      const value = field.value === "" ? null : Number(field.value);
      if (value !== savedLimitValue) {
        const button = $("basics-form").querySelector(
          'button[type="submit"], button.primary',
        );
        button.disabled = true;
        try {
          await request("/api/journey/academic-limit", {
            maxCredits: value,
            confirmed: value !== null,
          });
          const refreshed = await refreshCatalog(ctx);
          savedLimitValue = value;
          $("goal-credits").max = String(refreshed.student.maxCredits || 30);
          $("limit-note").innerHTML = creditLimitNote(
            refreshed.academicPlanning?.limit,
          );
          if (draft.goalCredits > (refreshed.student.maxCredits || 30)) {
            error(
              "목표 학점이 확인한 수강 한도를 넘어요. 목표 학점을 직접 조정해 주세요.",
            );
            return;
          }
        } catch (cause) {
          error(cause.message);
          return;
        } finally {
          button.disabled = false;
        }
      }
    }
    if (!$("goal-credits").checkValidity()) {
      $("goal-credits").reportValidity();
      return;
    }
    go("needs");
  });
}

export function renderTastePreferences(ctx) {
  const { $, progress, intro, setScreen, choice, features, saveDraft, go } =
    ctx;
  const draft = ctx.getDraft();
  setScreen(
    progress() +
      intro("수업 취향", "중요한 항목은 ★로 표시해 주세요.") +
      `<form id="needs-form"><div class="flow-paper taste-paper">${Object.entries(
        features,
      )
        .map(
          ([key, [label, question, labels]]) =>
            `<fieldset class="flow-row need"><legend>${label}</legend><button type="button" class="priority-star" data-priority="${key}" aria-pressed="${draft.targets[key].weight > 1}" aria-label="${label} 중요하게 반영" title="더 중요하게 반영">${draft.targets[key].weight > 1 ? "★" : "☆"}</button><input type="hidden" id="weight-${key}" value="${draft.targets[key].weight}" /><div class="choices">${[0.15, 0.5, 0.85, null].map((v, i) => choice(key, v === null ? "any" : v, i === 3 ? "상관없음" : labels[i], draft.targets[key].value === v)).join("")}</div></fieldset>`,
        )
        .join(
          "",
        )}<fieldset class="flow-row overall-priority"><legend>무엇을 더 우선할까요?</legend><div class="choices">${[
        ["balanced", "균형 있게"],
        ["taste", "수업 취향"],
        ["lifestyle", "공강·시간"],
      ]
        .map(([value, label]) =>
          choice(
            "recommend-priority",
            value,
            label,
            (draft.priority || "balanced") === value,
          ),
        )
        .join(
          "",
        )}</div></fieldset></div><div class="flow-actions"><button type="button" class="quiet" id="needs-back">← 시간·학점</button><button class="primary">교양 설정하기 →</button></div></form>`,
  );
  function capture() {
    for (const key of Object.keys(features)) {
      const value = document.querySelector(`[name="${key}"]:checked`).value;
      draft.targets[key] = {
        value: value === "any" ? null : Number(value),
        weight: Number($("weight-" + key).value),
      };
      document.querySelector(`[data-priority="${key}"]`).disabled =
        value === "any";
    }
    draft.priority = document.querySelector(
      '[name="recommend-priority"]:checked',
    ).value;
    saveDraft();
  }
  document.querySelectorAll("[data-priority]").forEach((button) =>
    button.addEventListener("click", () => {
      const key = button.dataset.priority,
        active = button.getAttribute("aria-pressed") !== "true";
      button.setAttribute("aria-pressed", String(active));
      button.textContent = active ? "★" : "☆";
      $("weight-" + key).value = active ? "3" : "1";
      capture();
    }),
  );
  document.querySelectorAll("[data-priority]").forEach((button) => {
    button.disabled = draft.targets[button.dataset.priority].value === null;
  });
  $("needs-form").addEventListener("change", capture);
  $("needs-back").addEventListener("click", () => {
    capture();
    go("basics");
  });
  $("needs-form").addEventListener("submit", (event) => {
    event.preventDefault();
    capture();
    go("general");
  });
}

export function renderElectivePreferences(ctx) {
  const {
    $,
    esc,
    progress,
    intro,
    setScreen,
    credits,
    saveDraft,
    go,
    error,
    request,
  } = ctx;
  const draft = ctx.getDraft();
  draft.general.fields ??= [];
  setScreen(
    progress() +
      intro("교양 선택", "듣고 싶은 과목을 담거나, 관심 분야로 추천받으세요.") +
      `<form id="general-form"><div class="credit-line" id="elective-credits"></div>${academicCreditCaption(ctx.getBootstrap())}<div class="flow-paper elective-paper"><section class="elective-direct" aria-labelledby="elective-direct-title"><h2 id="elective-direct-title">듣고 싶은 교양선택이 있나요?</h2><label class="visually-hidden" for="elective-search">교양선택 과목 이름</label><div class="elective-search-row"><input id="elective-search" type="search" maxlength="80" autocomplete="off" placeholder="과목 이름으로 검색" aria-controls="elective-results" /><button type="button" class="quiet" id="elective-search-button">검색</button></div><div class="subject-results" id="elective-results" hidden></div><p class="search-status" id="elective-search-status" role="status"></p><div id="elective-cart" class="keyword-tags" role="group" aria-label="직접 담은 교양선택"></div></section><label class="elective-toggle" for="general-auto"><span>남은 학점은 교양선택으로 추천받기</span><input id="general-auto" type="checkbox"${draft.general.autoAdd ? " checked" : ""} /></label><fieldset id="general-settings"><label for="elective-field">관심 분야 <span class="small-note">최대 3개 · 미선택 시 분야 무관</span></label><select id="elective-field"><option value="">분야를 불러오는 중…</option></select><div id="elective-fields" class="keyword-tags" role="group" aria-label="선택한 교양 분야"></div><p class="search-status" id="elective-field-status" role="status"></p><button type="button" class="quiet" id="retry-elective-fields" hidden>분야 다시 불러오기</button><label for="general-keywords">관심 키워드 <span class="small-note">선택</span></label><input id="general-keywords" type="text" value="${esc(draft.general.keywords)}" maxlength="100" placeholder="예: 심리, 영화, 경제" /></fieldset><p class="small-note">직접 담은 과목은 유지해요. 교양필수는 과목 선택에서 담아 주세요.</p><p id="general-description" class="visually-hidden" role="status"></p></div><div class="flow-actions"><button type="button" class="quiet" id="general-back">← 수업 취향</button><button class="primary" id="recommend-button">시간표 추천받기 →</button></div></form>`,
  );
  const form = $("general-form"),
    searchInput = $("elective-search"),
    recommendButton = $("recommend-button");
  let availableFields = [],
    loadingFields = false,
    submitting = false,
    searchState = { phase: "idle", busy: false },
    composingSearch = false;
  const alive = () => form.isConnected;
  const requiresSchoolElectives = () =>
    draft.general.autoAdd &&
    draft.goalCredits > credits() &&
    liveSchool(ctx.getBootstrap());
  function updateRecommendButton() {
    const waiting = loadingFields && requiresSchoolElectives();
    recommendButton.disabled = waiting || submitting || searchState.busy;
    recommendButton.textContent = submitting
      ? "시간표 준비 중…"
      : waiting
        ? "교양 분야 불러오는 중…"
        : "시간표 추천받기 →";
  }
  const optionalCourses = () =>
    ctx.getBootstrap().catalog.filter((c) => c.category === "교양선택");
  function drawSelection() {
    $("elective-credits").innerHTML =
      `<span>목표 ${draft.goalCredits}학점</span><span>직접 선택 ${credits()}학점</span><strong>남은 ${Math.max(0, draft.goalCredits - credits())}학점</strong>`;
    $("elective-cart").innerHTML = optionalCourses()
      .filter((c) => draft.courseIds.includes(c.id))
      .map(
        (c) =>
          `<button type="button" data-remove-elective="${esc(c.id)}" aria-label="${esc(c.name)} 선택 취소">${esc(c.name)} · ${c.credits}학점 ×</button>`,
      )
      .join("");
    updateRecommendButton();
  }
  function drawFields() {
    $("elective-field").innerHTML =
      `<option value="">분야를 골라 추가하세요</option>${availableFields.map((f) => `<option value="${esc(f)}"${draft.general.fields.includes(f) ? " disabled" : ""}>${esc(f)}</option>`).join("")}`;
    $("elective-fields").innerHTML = draft.general.fields
      .map(
        (f) =>
          `<button type="button" data-remove-field="${esc(f)}" aria-label="${esc(f)} 분야 선택 취소">${esc(f)} ×</button>`,
      )
      .join("");
  }
  async function loadFields() {
    loadingFields = true;
    updateRecommendButton();
    $("retry-elective-fields").hidden = true;
    try {
      const b = ctx.getBootstrap();
      const result = liveSchool(b)
        ? await request("/api/journey/elective-options", {})
        : {
            fields: [
              ...new Set(
                optionalCourses().flatMap((c) => c.generalFields || []),
              ),
            ],
          };
      if (!alive()) return;
      if (
        !Array.isArray(result.fields) ||
        result.fields.length > 100 ||
        result.fields.some((f) => typeof f !== "string" || !f || f.length > 200)
      )
        throw new Error("분야 정보를 다시 확인해 주세요.");
      availableFields = result.fields;
      drawFields();
      const missing = draft.general.fields.filter(
        (f) => !availableFields.includes(f),
      );
      $("elective-field-status").textContent = missing.length
        ? "이전 분야가 이번 학기에 없어요. 선택을 해제하고 다시 골라 주세요."
        : availableFields.length
          ? ""
          : "연결된 분야가 없어요. 과목명이나 키워드로 선택할 수 있어요.";
    } catch (cause) {
      if (!alive()) return;
      drawFields();
      $("elective-field-status").textContent = cause.message;
      $("retry-elective-fields").hidden = false;
    } finally {
      if (alive()) {
        loadingFields = false;
        updateRecommendButton();
      }
    }
  }
  $("retry-elective-fields").addEventListener("click", loadFields);
  $("elective-field").addEventListener("change", () => {
    const field = $("elective-field").value;
    if (
      !availableFields.includes(field) ||
      draft.general.fields.includes(field)
    )
      return;
    if (draft.general.fields.length >= 3) {
      error("관심 분야는 최대 3개까지 골라 주세요.");
      drawFields();
      return;
    }
    draft.general.fields.push(field);
    error("");
    saveDraft();
    drawFields();
  });
  $("elective-fields").addEventListener("click", (event) => {
    const button = event.target.closest("[data-remove-field]");
    if (!button) return;
    draft.general.fields = draft.general.fields.filter(
      (f) => f !== button.dataset.removeField,
    );
    $("elective-field-status").textContent = "";
    saveDraft();
    drawFields();
  });
  function drawSearch() {
    const query = subjectKey(searchInput.value.trim());
    const list = $("elective-results");
    list.hidden = !query;
    const found = query
      ? optionalCourses()
          .filter(
            (c) =>
              (c.eligible || c.completionStatus === "completed") &&
              subjectKey(c.name).includes(query),
          )
          .slice(0, 6)
      : [];
    list.innerHTML =
      found
        .map(
          (c) =>
            `<button type="button" class="subject-result" data-add-elective="${esc(c.id)}"${!c.eligible || draft.courseIds.includes(c.id) ? " disabled" : ""}><span><strong>${esc(c.name)}</strong><small>${c.credits}학점 · 교양선택${c.completionStatus === "completed" ? " · 이수 완료" : draft.courseIds.includes(c.id) ? " · 선택됨" : ""}</small></span><span class="result-add" aria-hidden="true">${draft.courseIds.includes(c.id) || !c.eligible ? "✓" : "+"}</span></button>`,
        )
        .join("") ||
      (query
        ? `<p class="no-search-result">${query.length < 2 ? "과목 이름을 두 글자 이상 입력해 주세요." : searchState.phase === "complete" ? "이번 학기 교양선택 검색 결과가 없어요." : searchState.phase === "error" ? "검색을 완료하지 못했어요. 다시 검색해 주세요." : "과목을 찾고 있어요…"}</p>`
        : "");
  }
  const nameSearch = createNameSearch({
    alive,
    async run(query) {
      if (liveSchool(ctx.getBootstrap())) {
        await request("/api/journey/search-electives", { query });
        if (!alive()) return;
        await refreshCatalog(ctx);
      }
      if (!alive()) return;
      drawSelection();
      drawSearch();
    },
    state(value) {
      searchState = value;
      updateRecommendButton();
      $("elective-search-button").disabled =
        value.phase === "loading" && value.busy;
      $("elective-results").setAttribute("aria-busy", String(value.busy));
      $("elective-search-status").textContent =
        value.phase === "error" ? value.error.message : "";
      drawSearch();
    },
  });
  searchInput.addEventListener("input", () => {
    nameSearch.input(searchInput.value, composingSearch);
  });
  searchInput.addEventListener("compositionstart", () => {
    composingSearch = true;
    nameSearch.input(searchInput.value, true);
  });
  searchInput.addEventListener("compositionend", () => {
    composingSearch = false;
    nameSearch.input(searchInput.value);
  });
  searchInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing && event.keyCode !== 229) {
      event.preventDefault();
      nameSearch.submit();
    }
  });
  $("elective-search-button").addEventListener("click", () =>
    nameSearch.submit(),
  );
  $("elective-results").addEventListener("click", (event) => {
    const button = event.target.closest("[data-add-elective]");
    const course = optionalCourses().find(
      (c) => c.id === button?.dataset.addElective && c.eligible,
    );
    if (!course || draft.courseIds.includes(course.id)) return;
    if (draft.courseIds.length >= 10) {
      error("과목은 최대 10개까지 담을 수 있어요.");
      return;
    }
    if (credits() + course.credits > draft.goalCredits) {
      error(
        "목표 학점을 넘어요. 시간·학점 화면에서 목표를 높이거나 다른 과목을 빼 주세요.",
      );
      return;
    }
    draft.courseIds.push(course.id);
    draft.general.excludedCourseIds = draft.general.excludedCourseIds.filter(
      (id) => id !== course.id,
    );
    searchInput.value = "";
    nameSearch.input("");
    $("elective-search-status").textContent = "";
    error("");
    saveDraft();
    drawSelection();
    drawSearch();
  });
  $("elective-cart").addEventListener("click", (event) => {
    const button = event.target.closest("[data-remove-elective]");
    if (!button) return;
    draft.courseIds = draft.courseIds.filter(
      (id) => id !== button.dataset.removeElective,
    );
    delete draft.pins[button.dataset.removeElective];
    saveDraft();
    drawSelection();
    drawSearch();
  });
  const excluded = draft.general.excludedCourseIds;
  if (excluded.length) {
    const details = document.createElement("details");
    details.className = "elective-exclusions";
    details.innerHTML = `<summary>제외한 교양 ${excluded.length}개</summary><div class="keyword-tags">${excluded
      .map((id) => {
        const name =
          ctx.getBootstrap().catalog.find((course) => course.id === id)?.name ||
          "이전 교양";
        return `<button type="button" data-restore-elective="${esc(id)}" aria-label="${esc(name)} 다시 추천에 포함">${esc(name)} ×</button>`;
      })
      .join("")}</div>`;
    $("general-settings").append(details);
    details.querySelectorAll("[data-restore-elective]").forEach((button) =>
      button.addEventListener("click", () => {
        const before = draft.general.excludedCourseIds;
        draft.general.excludedCourseIds = before.filter(
          (id) => id !== button.dataset.restoreElective,
        );
        if (!saveDraft()) {
          draft.general.excludedCourseIds = before;
          return;
        }
        renderElectivePreferences(ctx);
      }),
    );
  }
  function capture() {
    draft.general.autoAdd = $("general-auto").checked;
    draft.general.keywords = $("general-keywords").value.trim();
    draft.general.priorityCategory = "any";
    $("general-settings").disabled = !draft.general.autoAdd;
    $("general-description").textContent = draft.general.autoAdd
      ? "교양선택만 함께 추천해요."
      : "직접 선택한 과목으로만 시간표를 만들어요.";
    updateRecommendButton();
    saveDraft();
  }
  $("general-form").addEventListener("change", capture);
  $("general-keywords").addEventListener("input", capture);
  $("general-back").addEventListener("click", () => {
    capture();
    go("needs");
  });
  $("general-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    capture();
    if (recommendButton.disabled) return;
    if (requiresSchoolElectives()) {
      submitting = true;
      updateRecommendButton();
      try {
        await request("/api/journey/prepare-general", {
          keywords: draft.general.keywords,
          courseIds: [...draft.courseIds],
          goalCredits: draft.goalCredits,
          fields: [...draft.general.fields],
        });
        if (!alive()) return;
        await refreshCatalog(ctx);
      } catch (cause) {
        try {
          await refreshCatalog(ctx);
        } catch {}
        if (!alive()) return;
        error(cause.message);
        submitting = false;
        updateRecommendButton();
        return;
      }
    }
    if (alive()) go("results");
  });
  capture();
  drawSelection();
  loadFields();
}
