import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { chromium } from "playwright";
import AxeBuilder from "@axe-core/playwright";
const url = process.env.TEST_URL || "http://127.0.0.1:8784";
assert(["127.0.0.1", "localhost"].includes(new URL(url).hostname));
const browser = await chromium.launch({
  headless: true,
  channel: process.env.BROWSER_CHANNEL || "msedge",
});
try {
  const context = await browser.newContext({
    viewport: { width: 1280, height: 1000 },
    reducedMotion: "reduce",
  });
  const page = await context.newPage(),
    errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  assert.equal(
    (await (await page.request.get(url + "/api/health")).json()).academicSetup
      .enabled,
    false,
  );
  await page.request.post(url + "/api/auth/demo", { data: {} });
  const me = await (await page.request.get(url + "/api/auth/me")).json();
  const boot = await (
    await page.request.get(url + "/api/journey/bootstrap")
  ).json();
  const fields = [
    "assignment",
    "teamwork",
    "exam",
    "difficulty",
    "grading",
    "attendance",
    "atmosphere",
  ];
  const draft = {
    version: 1,
    owner: me.user.id,
    dataVersion: boot.dataVersion,
    courseIds: ["data-structures"],
    pins: {},
    blockedTimes: [],
    earliestStart: 540,
    goalCredits: 3,
    timeMode: "any",
    distribution: "any",
    priority: "taste",
    preferredFreeDays: [],
    hardDays: false,
    targets: Object.fromEntries(
      fields.map((k) => [
        k,
        { value: k === "assignment" ? 0.15 : null, weight: 1 },
      ]),
    ),
    general: {
      autoAdd: false,
      keywords: "",
      priorityCategory: "any",
      excludedCourseIds: [],
      fields: [],
    },
  };
  await page.goto(url + "/login.html");
  await page.evaluate(
    (d) =>
      sessionStorage.setItem("ssutime-desktop-draft-v1", JSON.stringify(d)),
    draft,
  );
  await page.goto(url + "/results.html");
  await page.locator("#compare-taste-submit").waitFor({ state: "attached" });
  await page.locator('[data-plan="1"]').click();
  const oldCalendar = await page.locator(".calendar").innerHTML();
  const oldOverview = await page.locator(".plan-overview").innerHTML();
  const oldComparison = await page.locator(".plan-comparison").innerHTML();
  const oldStored = await page.evaluate(() =>
    sessionStorage.getItem("ssutime-desktop-draft-v1"),
  );
  const compare = async (value) => {
    if (!(await page.locator(".taste-editor").evaluate((node) => node.open)))
      await page.locator(".taste-editor summary").click();
    await page.locator("#compare-level").selectOption(value);
    await page.locator("#compare-taste-submit").click();
    await page.locator("#undo-taste").waitFor();
  };
  const failDraftWrites = async (enabled) =>
    page.evaluate((enabled) => {
      if (enabled) {
        window.originalDraftSetItem = Storage.prototype.setItem;
        Storage.prototype.setItem = function (key, value) {
          if (key === "ssutime-desktop-draft-v1")
            throw new DOMException(
              "Authored test: storage full",
              "QuotaExceededError",
            );
          return window.originalDraftSetItem.call(this, key, value);
        };
      } else {
        Storage.prototype.setItem = window.originalDraftSetItem;
        delete window.originalDraftSetItem;
      }
    }, enabled);
  // A server success must not look perpetually busy when committing the draft fails.
  await failDraftWrites(true);
  await page.locator(".taste-editor summary").click();
  await page.locator("#compare-level").selectOption("0.85");
  await page.locator("#compare-taste-submit").click();
  await page.locator("#page-error").filter({ hasText: "임시 저장" }).waitFor();
  assert.match(
    await page.locator("#taste-compare-status").textContent(),
    /저장.*유지/,
  );
  assert.equal(await page.locator(".calendar").innerHTML(), oldCalendar);
  assert.equal(
    await page.evaluate(() =>
      sessionStorage.getItem("ssutime-desktop-draft-v1"),
    ),
    oldStored,
  );
  assert(await page.locator("#compare-taste-submit").isEnabled());
  assert.equal(await page.locator("#undo-taste").count(), 0);
  await failDraftWrites(false);
  await compare("0.85");
  const beforeFailedUndo = await page.evaluate(() =>
    sessionStorage.getItem("ssutime-desktop-draft-v1"),
  );
  const beforeFailedUndoCalendar = await page.locator(".calendar").innerHTML();
  await failDraftWrites(true);
  await page.locator("#undo-taste").click();
  await page.locator("#page-error").filter({ hasText: "임시 저장" }).waitFor();
  assert.match(
    await page.locator("#taste-compare-status").textContent(),
    /저장.*유지/,
  );
  assert.equal(
    await page.evaluate(() =>
      sessionStorage.getItem("ssutime-desktop-draft-v1"),
    ),
    beforeFailedUndo,
  );
  assert.equal(
    await page.locator(".calendar").innerHTML(),
    beforeFailedUndoCalendar,
  );
  assert(await page.locator("#undo-taste").isEnabled());
  await failDraftWrites(false);
  await page.locator("#undo-taste").click();
  await page
    .locator("#taste-compare-status")
    .filter({ hasText: "되돌렸어요" })
    .waitFor({ state: "attached" });
  assert.equal(await page.locator(".calendar").innerHTML(), oldCalendar);
  assert.equal(await page.locator(".plan-overview").innerHTML(), oldOverview);
  assert.equal(
    await page.locator(".plan-comparison").innerHTML(),
    oldComparison,
  );
  assert.equal(
    await page.locator('[data-plan="1"]').getAttribute("aria-pressed"),
    "true",
  );
  assert.equal(
    await page.evaluate(() =>
      sessionStorage.getItem("ssutime-desktop-draft-v1"),
    ),
    oldStored,
  );
  assert.equal(await page.locator("#undo-taste").count(), 0);
  await compare("0.85");
  const changed = await page.evaluate(() =>
    sessionStorage.getItem("ssutime-desktop-draft-v1"),
  );
  await page.route("**/api/journey/undo-taste", (r) =>
    r.fulfill({ status: 503, json: { detail: { message: "가상 연결 오류" } } }),
  );
  await page.locator("#undo-taste").click();
  await page
    .locator("#taste-compare-status")
    .filter({ hasText: "가상 연결 오류" })
    .waitFor({ state: "attached" });
  assert.equal(
    await page.evaluate(() =>
      sessionStorage.getItem("ssutime-desktop-draft-v1"),
    ),
    changed,
  );
  assert(await page.locator("#undo-taste").isEnabled());
  await page.unroute("**/api/journey/undo-taste");
  await page.route("**/api/journey/undo-taste", (r) =>
    r.fulfill({ json: { plan: { id: "wrong", metrics: {} }, meta: {} } }),
  );
  await page.locator("#undo-taste").click();
  await page
    .locator("#taste-compare-status")
    .filter({ hasText: "검증 응답" })
    .waitFor({ state: "attached" });
  assert.equal(
    await page.evaluate(() =>
      sessionStorage.getItem("ssutime-desktop-draft-v1"),
    ),
    changed,
  );
  await page.unroute("**/api/journey/undo-taste");
  await page.route("**/api/journey/undo-taste", (r) =>
    r.fulfill({
      status: 409,
      json: { detail: { code: "catalog_changed", message: "가상 버전 변경" } },
    }),
  );
  const changedCalendar = await page.locator(".calendar").innerHTML();
  await page.route("**/api/journey/recommend", (r) =>
    r.fulfill({
      status: 503,
      json: { detail: { message: "최신 자료 재계산 오류" } },
    }),
  );
  await page.locator("#undo-taste").click();
  await page
    .locator("#taste-compare-status")
    .filter({ hasText: "최신 자료 재계산 오류" })
    .waitFor({ state: "attached" });
  assert.equal(
    await page.evaluate(() =>
      sessionStorage.getItem("ssutime-desktop-draft-v1"),
    ),
    changed,
  );
  assert.equal(await page.locator(".calendar").innerHTML(), changedCalendar);
  assert(await page.locator("#undo-taste").isEnabled());
  await page.unroute("**/api/journey/recommend");
  await page.locator("#undo-taste").click();
  await page
    .locator("#taste-compare-status")
    .filter({ hasText: "최신 자료로 다시 계산" })
    .waitFor({ state: "attached" });
  assert.equal(
    JSON.parse(
      await page.evaluate(() =>
        sessionStorage.getItem("ssutime-desktop-draft-v1"),
      ),
    ).targets.assignment.value,
    0.15,
  );
  await page.unroute("**/api/journey/undo-taste");
  assert.deepEqual(errors, []);

  // The real connection component against explicitly mocked jobs. No real school identity/source.
  await page.goto(url + "/login.html");
  let job = null,
    polls = 0,
    pollFailures = 0,
    starts = 0,
    lostStartReply = true,
    lostCancelReply = true,
    lostRetryReply = true,
    latestFailures = 0,
    latestReads = 0,
    rejectStart = false,
    rejectStatus = 400,
    dropBeforeCreate = false,
    heldPoll = null,
    calls = [];
  const preview = {
    notice: "가상 검증 자료 · 실제 강의평 아님",
    dataVersion: "fake-v1",
    connected: true,
    connectedSections: 2,
    sources: [
      {
        id: "fake-source",
        courseName: "가상 과목",
        professors: ["가상 교수"],
        reviewCount: 3,
        ready: true,
        message: "과목·교수 일치",
        sections: [
          {
            id: "fake-s",
            courseId: "fake-c",
            division: "01",
            credits: 3,
            meetings: [{ day: 0, start: 540, end: 615 }],
          },
        ],
      },
    ],
  };
  await page.route("**/api/journey/local-reviews", (r) =>
    r.fulfill({ json: preview }),
  );
  await page.route("**/api/journey/analysis-jobs**", async (r) => {
    const path = new URL(r.request().url()).pathname;
    calls.push(path);
    if (path.endsWith("/cancel")) {
      job = {
        ...job,
        state: "cancelled",
        phase: "분석 취소됨",
        result: { message: "취소했어요" },
      };
      if (lostCancelReply) {
        lostCancelReply = false;
        return r.abort("failed");
      }
    } else if (path.endsWith("/retry")) {
      job = {
        id: "fake-retry",
        state: "running",
        phase: "체크포인트 재사용 중",
        completed: 1,
        total: 3,
      };
      if (lostRetryReply) {
        lostRetryReply = false;
        return r.abort("failed");
      }
    } else if (r.request().method() === "POST") {
      starts++;
      assert.deepEqual(r.request().postDataJSON(), {
        dataVersion: "fake-v1",
        sourceIds: ["fake-source"],
      });
      if (rejectStart)
        return r.fulfill({
          status: rejectStatus,
          json: { detail: { message: "가상 입력 검증 실패" } },
        });
      if (dropBeforeCreate) return r.abort("failed");
      job = {
        id: "fake-job",
        state: "running",
        phase: "가상 분석 중",
        completed: 1,
        total: 3,
      };
      if (lostStartReply) {
        lostStartReply = false;
        return r.abort("failed");
      }
    } else if (path.endsWith("/analysis-jobs")) {
      latestReads++;
      if (latestFailures-- > 0)
        return r.fulfill({
          status: 503,
          json: { detail: { message: "가상 최근 작업 조회 실패" } },
        });
      return r.fulfill({ json: { job } });
    } else {
      polls++;
      if (heldPoll) {
        const barrier = heldPoll,
          previous = structuredClone(job);
        heldPoll = null;
        barrier.entered();
        await barrier.release;
        return r.fulfill({ json: previous });
      }
      if (pollFailures-- > 0)
        return r.fulfill({
          status: 503,
          json: { detail: { message: "가상 상태 조회 오류" } },
        });
    }
    return r.fulfill({ json: job });
  });
  const mount = async () =>
    page.evaluate(async () => {
      document.getElementById("connection-test-dialog")?.remove();
      const dialog = document.createElement("dialog");
      dialog.id = "connection-test-dialog";
      dialog.setAttribute("aria-labelledby", "test-dialog-heading");
      dialog.innerHTML =
        '<h2 id="test-dialog-heading">가상 연결 검증</h2><div id="test-connection-root"></div>';
      document.body.append(dialog);
      dialog.showModal();
      const { mountReviewConnection } = await import("/review-connection.js");
      const esc = (v) =>
        String(v ?? "").replace(
          /[&<>"']/g,
          (c) =>
            ({
              "&": "&amp;",
              "<": "&lt;",
              ">": "&gt;",
              '"': "&quot;",
              "'": "&#39;",
            })[c],
        );
      await mountReviewConnection(
        document.getElementById("test-connection-root"),
        async (path, body, method) => {
          const response = await fetch(path, {
            method: method || (body === undefined ? "GET" : "POST"),
            headers: { "Content-Type": "application/json" },
            ...(body === undefined ? {} : { body: JSON.stringify(body) }),
          });
          const value = await response.json();
          if (!response.ok) {
            const failure = new Error(value.detail?.message || "가상 오류");
            failure.status = response.status;
            throw failure;
          }
          return value;
        },
        esc,
      );
    });
  await mount();
  await page.locator("#start-review-analysis").click();
  await page.locator("#cancel-review-job").waitFor({ timeout: 3000 });
  assert.equal(starts, 1);
  assert(await page.locator("#start-review-analysis").isDisabled());
  assert(await page.locator("#unbind-local-reviews").isDisabled());
  await page.locator("#cancel-review-job").click();
  await page.locator("#retry-review-job").waitFor();
  await page.locator("#retry-review-job").click();
  await page
    .locator("#analysis-job")
    .filter({ hasText: "체크포인트 재사용" })
    .waitFor();
  // Reopening recovers the persisted job instead of starting duplicate work.
  await page.evaluate(() =>
    document.getElementById("connection-test-dialog").close(),
  );
  await mount();
  assert(await page.locator("#cancel-review-job").isVisible());
  pollFailures = 1;
  job = {
    ...job,
    state: "completed",
    phase: "분석·연결 완료",
    result: { message: "가상 연결 완료" },
  };
  await page
    .locator("#review-connection-error")
    .filter({ hasText: "가상 상태 조회 오류" })
    .waitFor();
  await page.locator("#apply-review-result").waitFor({ timeout: 12000 });
  assert.equal(
    await page.locator("#review-connection-error").textContent(),
    "",
  );
  assert.equal(starts, 1);
  // A failed lookup can also be retried explicitly without restarting analysis.
  await page.evaluate(() =>
    document.getElementById("connection-test-dialog").close(),
  );
  job = {
    id: "fake-manual",
    state: "running",
    phase: "가상 수동 복구 분석 중",
    completed: 1,
    total: 3,
  };
  await mount();
  pollFailures = 1;
  await page.locator("#refresh-review-job").waitFor();
  job = {
    ...job,
    state: "completed",
    phase: "분석·연결 완료",
    result: { message: "가상 연결 완료" },
  };
  await page.locator("#refresh-review-job").click();
  await page.locator("#apply-review-result").waitFor();
  assert.equal(
    await page.locator("#review-connection-error").textContent(),
    "",
  );
  assert(await page.locator("#refresh-review-job").isHidden());
  // A response that started before cancellation must not resurrect running state.
  await page.evaluate(() =>
    document.getElementById("connection-test-dialog").close(),
  );
  job = {
    id: "fake-race",
    state: "running",
    phase: "가상 취소 전 상태",
    completed: 1,
    total: 3,
  };
  await mount();
  let releaseOld, enteredOld;
  const startedOld = new Promise((resolve) => {
    enteredOld = resolve;
  });
  heldPoll = {
    entered: enteredOld,
    release: new Promise((resolve) => {
      releaseOld = resolve;
    }),
  };
  try {
    await startedOld;
    await page.locator("#cancel-review-job").click();
    await page.locator("#retry-review-job").waitFor();
    const oldResponse = page.waitForResponse(
      (r) => r.request().method() === "GET" && r.url().endsWith("/fake-race"),
    );
    releaseOld();
    await (await oldResponse).finished();
    await page.waitForTimeout(200);
    assert.match(
      await page.locator("#analysis-job").textContent(),
      /분석 취소됨/,
    );
    assert.equal(await page.locator("#cancel-review-job").count(), 0);
  } finally {
    releaseOld();
  }
  await page.evaluate(() =>
    document.getElementById("connection-test-dialog").close(),
  );
  job = {
    id: "fake-final",
    state: "completed",
    phase: "분석·연결 완료",
    result: { message: "가상 연결 완료" },
  };
  await mount();
  assert.equal(starts, 1);
  // A lost reply and failed reconciliation leave creation locked until a GET succeeds.
  lostStartReply = true;
  latestFailures = 1;
  await page.locator("#start-review-analysis").click();
  await page.locator("#refresh-review-job").waitFor();
  assert(await page.locator("#start-review-analysis").isDisabled());
  assert(await page.locator("#unbind-local-reviews").isDisabled());
  assert(await page.locator("#apply-review-result").isDisabled());
  assert.equal(starts, 2);
  job = {
    ...job,
    state: "completed",
    phase: "분석·연결 완료",
    result: { message: "가상 연결 완료" },
  };
  await page.locator("#refresh-review-job").click();
  await page.locator("#start-review-analysis").waitFor({ state: "visible" });
  await page.waitForFunction(
    () => !document.getElementById("start-review-analysis").disabled,
  );
  assert.equal(starts, 2);
  // Definite validation failures retain their own message and do not trigger recovery GETs.
  rejectStart = true;
  const previousReads = latestReads;
  await page.locator("#start-review-analysis").click();
  await page
    .locator("#review-connection-error")
    .filter({ hasText: "가상 입력 검증 실패" })
    .waitFor();
  assert.equal(latestReads, previousReads);
  assert(await page.locator("#start-review-analysis").isEnabled());
  rejectStart = false;
  // If no job was accepted, preserve the error and permit an explicit new attempt.
  await page.evaluate(() =>
    document.getElementById("connection-test-dialog").close(),
  );
  job = null;
  await mount();
  dropBeforeCreate = true;
  await page.locator("#start-review-analysis").click();
  await page.waitForFunction(
    () =>
      document.getElementById("review-connection-error").textContent.length >
        0 && !document.getElementById("start-review-analysis").disabled,
  );
  assert.equal(await page.locator("#apply-review-result").count(), 0);
  assert.equal(starts, 4);
  dropBeforeCreate = false;
  rejectStart = true;
  rejectStatus = 409;
  await page.locator("#start-review-analysis").click();
  await page
    .locator("#review-connection-error")
    .filter({ hasText: "가상 입력 검증 실패" })
    .waitFor();
  await page.waitForFunction(
    () => !document.getElementById("start-review-analysis").disabled,
  );
  assert.equal(starts, 5);
  assert.equal(await page.locator("#apply-review-result").count(), 0);
  rejectStart = false;
  await page.evaluate(() =>
    document.getElementById("connection-test-dialog").close(),
  );
  job = {
    id: "fake-final",
    state: "completed",
    phase: "분석·연결 완료",
    result: { message: "가상 연결 완료" },
  };
  await mount();
  assert(await page.locator("#start-review-analysis").isEnabled());
  for (const width of [1280, 320]) {
    await page.setViewportSize({ width, height: 1000 });
    const report = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    assert.deepEqual(
      report.violations.map((v) => ({
        id: v.id,
        nodes: v.nodes.map((n) => n.target),
      })),
      [],
    );
    assert(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    );
    await mkdir("artifacts/jobs-ui", { recursive: true });
    await page.screenshot({
      path: `artifacts/jobs-ui/connection-${width}.png`,
      fullPage: true,
    });
  }
  await page.evaluate(() =>
    document.getElementById("connection-test-dialog").close(),
  );
  const count = polls;
  await page.waitForTimeout(1750);
  assert.equal(polls, count);
  assert.equal(calls.filter((p) => p.endsWith("/retry")).length, 1);
  assert(
    !JSON.stringify(
      await page.evaluate(() => ({ ...sessionStorage })),
    ).includes("가상 분석 중"),
  );
  assert.deepEqual(errors, []);
  console.log(
    "Jobs/undo browser: lost mutation replies/reconciliation, definite rejection/non-acceptance, storage/undo preservation, status recovery, late response isolation, responsive Axe passed.",
  );
} finally {
  await browser.close();
}
