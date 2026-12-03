import assert from "node:assert/strict";
import { mkdir, readFile } from "node:fs/promises";
import { chromium } from "playwright";
import AxeBuilder from "@axe-core/playwright";
const url = process.env.TEST_URL || "http://127.0.0.1:8770";
const target = new URL(url);
assert(
  target.protocol === "http:" &&
    ["127.0.0.1", "localhost"].includes(target.hostname) &&
    !target.username &&
    !target.password,
  "Use an isolated loopback test server, not an external service",
);
const browser = await chromium.launch({
  headless: true,
  ...(process.env.BROWSER_CHANNEL
    ? { channel: process.env.BROWSER_CHANNEL }
    : {}),
});
await mkdir("artifacts", { recursive: true });
try {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1040 },
    acceptDownloads: true,
    reducedMotion: "reduce",
  });
  const page = await context.newPage(),
    errors = [];
  const health = await (await page.request.get(url + "/api/health")).json();
  assert.equal(health.project, "ssu-time-team");
  assert.equal(
    health.academicSetup?.enabled,
    false,
    "Disable school login on the test server",
  );
  let schoolCalls = 0,
    states = 0;
  page.on("pageerror", (e) => errors.push(e.message));
  await page.route("**/api/auth/usaint", (route) => {
    schoolCalls++;
    return route.fulfill({
      status: 503,
      json: { detail: { message: "가짜 학교 인증 실패" } },
    });
  });
  await page.route("**/api/catalog/search", () => {
    throw new Error("No school lookup in this test");
  });
  const ready = async () => {
    await page.waitForFunction(() => document.body.dataset.ready === "true");
  };
  const choose = async (selector) => {
    const input = page.locator(selector);
    if (!(await input.isChecked())) await input.locator("..").click();
    assert(await input.isChecked(), selector);
  };
  const inspect = async (name) => {
    const result = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    assert.deepEqual(
      result.violations.map((v) => ({
        id: v.id,
        nodes: v.nodes.map((n) => n.target),
      })),
      [],
      name,
    );
    assert(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
      name + " document overflow",
    );
    states++;
    await page.screenshot({
      path: "artifacts/desktop-" + name + ".png",
      fullPage: true,
    });
  };
  await page.goto(url);
  await ready();
  await inspect("login-entry");
  await page.keyboard.press("Tab");
  assert.equal(
    await page
      .locator(".skip")
      .evaluate((node) => node === document.activeElement),
    true,
  );
  await page.keyboard.press("Enter");
  assert.equal(await page.evaluate(() => document.activeElement.id), "main");
  assert.equal(await page.locator(".sidebar").count(), 0);
  assert.equal(await page.locator(".hero").count(), 0);
  assert.equal(await page.locator("#school-login").count(), 1);
  await page.locator("#student-id").fill("20260001");
  await page.locator("#school-password").fill("FAKE_UI_PASSWORD_ONLY");
  await page.locator("#school-submit").click();
  await page.locator("#page-error").filter({ hasText: "연결 준비" }).waitFor();
  assert.equal(schoolCalls, 0);
  assert.equal(await page.locator("#school-password").inputValue(), "");
  assert.equal(await page.evaluate(() => JSON.stringify(sessionStorage)), "{}");
  await page.locator("#demo-login").click();
  await page.waitForURL("**/courses.html");
  await ready();
  assert.equal(
    await page
      .locator(".mode-chip")
      .filter({ hasText: /^예제 체험$/ })
      .textContent(),
    "예제 체험",
  );
  await page.locator("#course-search").fill("선형");
  await page.locator(".no-search-result").waitFor();
  assert.equal(await page.locator('[data-course="linear-algebra"]').count(), 0);
  await page.locator("#course-search").fill("");
  assert.equal(await page.locator("[data-course]").count(), 0);
  for (const [id, query] of [
    ["data-structures", "자료"],
    ["architecture", "구조"],
    ["web-programming", "웹"],
  ]) {
    await page.locator("#course-search").fill(query);
    await page.locator(`[data-course="${id}"]`).click();
  }
  // Required general courses must be explicit choices, never automatic fillers.
  await page.locator('[data-subject-kind="required"]').click();
  await page.locator("#course-search").fill("사고");
  await page.locator('[data-course="writing"]').click();
  assert.equal(await page.locator("#selected-credits").textContent(), "12학점");
  await inspect("courses");
  await page.locator("#courses-next").click();
  await page.waitForURL("**/basics.html");
  await ready();
  await page.locator("#goal-credits").fill("15");
  await choose('[name="time-mode"][value="early"]');
  await page.locator('[name="time-mode"][value="early"]').focus();
  await page.keyboard.press("ArrowRight");
  assert(await page.locator('[name="time-mode"][value="late"]').isChecked());
  await page.keyboard.press("ArrowLeft");
  assert(await page.locator('[name="time-mode"][value="early"]').isChecked());
  await choose('[name="distribution"][value="compact"]');
  await choose('[name="free-day"][value="4"]');
  await inspect("basics");
  await page.getByRole("button", { name: "수업 취향 고르기" }).click();
  await page.waitForURL("**/needs.html");
  await ready();
  assert.equal(await page.locator(".need").count(), 7);
  for (const name of ["assignment", "teamwork", "exam"])
    await choose(`[name="${name}"][value="0.15"]`);
  await page.locator('[data-priority="assignment"]').click();
  assert(await page.locator('[data-priority="grading"]').isDisabled());
  await choose('[name="recommend-priority"][value="lifestyle"]');
  await inspect("needs");
  await page.getByRole("button", { name: "교양 설정하기" }).click();
  await page.waitForURL("**/general.html");
  await ready();
  assert.equal(
    await page.locator("#elective-credits strong").textContent(),
    "남은 3학점",
  );
  for (const id of ["elective-cart", "elective-fields"])
    assert.equal(await page.locator("#" + id).getAttribute("role"), "group");
  await page.locator("#general-keywords").fill("글쓰기");
  await inspect("general");
  const before = await page.evaluate(() =>
    JSON.parse(sessionStorage.getItem("ssutime-desktop-draft-v1")),
  );
  assert.equal(before.goalCredits, 15);
  assert.equal(before.targets.assignment.weight, 3);
  assert.equal(before.priority, "lifestyle");
  assert.equal(before.general.keywords, "글쓰기");
  assert(!JSON.stringify(before).includes("FAKE_UI_PASSWORD_ONLY"));
  const answerPromise = page.waitForResponse((r) =>
    r.url().endsWith("/api/journey/recommend"),
  );
  await page.locator("#recommend-button").click();
  await page.waitForURL("**/results.html");
  await ready();
  const answer = await (await answerPromise).json();
  assert(answer.plans.length >= 1);
  assert(answer.meta.goalMatched);
  assert.equal(answer.meta.priorityRequested, "lifestyle");
  assert.equal(answer.meta.priorityApplied, "lifestyle");
  assert.equal(await page.locator(".plan-overview").count(), 1);
  assert(answer.plans.every((p) => p.summary.highlights.length <= 3));
  assert.equal(answer.plans[0].credits, 15);
  assert.deepEqual(
    new Set(answer.plans[0].addedCourseIds),
    new Set(["humanities"]),
  );
  assert.equal(await page.locator(".event").count(), 10);
  await inspect("results");
  await page.locator("#reasons-button").click();
  await page.locator("#detail-dialog").waitFor();
  assert.match(await page.locator("#dialog-content").textContent(), /TF-IDF/);
  await page
    .locator("#dialog-content summary")
    .filter({ hasText: /추천 점수.*구성/ })
    .click();
  assert.equal(
    await page.locator("#dialog-content .score-table tbody tr").count(),
    5,
  );
  assert.match(
    await page.locator("#dialog-content").textContent(),
    /만족 확률/,
  );
  await inspect("reasons");
  await page.keyboard.press("Escape");
  await page.locator(".event").first().click();
  await page.locator("#detail-dialog").waitFor();
  await inspect("course-detail");
  await page.locator("#close-dialog").click();
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.locator("#export-png").click(),
  ]);
  assert.match(download.suggestedFilename(), /예제.png$/);
  await download.saveAs("artifacts/desktop-timetable.png");
  const png = await readFile("artifacts/desktop-timetable.png");
  assert.equal(png.readUInt32BE(16), 1400);
  assert.equal(png.readUInt32BE(20), 1100);
  // Save through the new endpoint, then lose only the response: retry must remain one record.
  let saveCount = 0;
  await page.route("**/api/journey/plans", async (route) => {
    if (route.request().method() !== "POST") return route.continue();
    saveCount++;
    const response = await route.fetch();
    if (saveCount === 1)
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: "{",
      });
    return route.fulfill({ response });
  });
  await page.locator("#save-timetable").click();
  await page.locator("#save-name").fill("<script>TEST_TEXT_ONLY</script>");
  await inspect("save-form");
  await page.locator("#save-submit").click();
  await page
    .locator("#save-submit")
    .filter({ hasText: "같은 요청 다시 시도" })
    .waitFor();
  await inspect("save-response-lost");
  const pending = await page.evaluate(() =>
    JSON.parse(sessionStorage.getItem("ssutime-desktop-save-attempt-v1")),
  );
  assert(/^[a-f0-9]{32}$/.test(pending.id));
  assert(!JSON.stringify(pending).includes("TEST_TEXT_ONLY"));
  await page.locator("#close-dialog").click();
  await page.reload();
  await ready();
  await page.locator("#save-timetable").click();
  await page.locator("#save-name").fill("<script>TEST_TEXT_ONLY</script>");
  await page.locator("#save-submit").click();
  await page.locator("#save-status").filter({ hasText: "완료" }).waitFor();
  assert.equal(saveCount, 2);
  assert.equal(
    await page.evaluate(() =>
      sessionStorage.getItem("ssutime-desktop-save-attempt-v1"),
    ),
    null,
  );
  await inspect("save-complete");
  await page.locator("#close-dialog").click();
  await page.unroute("**/api/journey/plans");
  await page.locator("#open-saved").click();
  await page.locator("[data-restore]").waitFor();
  assert.equal(await page.locator("[data-restore]").count(), 1);
  assert.match(
    await page.locator("#saved-items").textContent(),
    /<script>TEST_TEXT_ONLY<\/script>/,
  );
  assert.equal(await page.locator("#saved-items script").count(), 0);
  await inspect("saved-list");
  await page.locator("#restore-preferences").click();
  await page.waitForURL("**/basics.html");
  await ready();
  assert.equal(await page.locator("#goal-credits").inputValue(), "15");
  assert.equal(
    await page.evaluate(
      () =>
        JSON.parse(sessionStorage.getItem("ssutime-desktop-draft-v1")).priority,
    ),
    "lifestyle",
  );
  await page.goto(url + "/results.html");
  await ready();
  const unchanged = await page.evaluate(() =>
    sessionStorage.getItem("ssutime-desktop-draft-v1"),
  );
  await page.route("**/api/journey/preferences", (route) =>
    route.fulfill({
      json: {
        value: {
          dataVersion: "synthetic-catalog-v1",
          request: {
            courseIds: before.courseIds,
            goalCredits: 2,
            distribution: "any",
            general: before.general,
            preferences: {},
            analyzer: "rules",
          },
        },
      },
    }),
  );
  await page.locator("#open-saved").click();
  await page.locator("#restore-preferences").click();
  await page.locator("#page-error").filter({ hasText: "목표 학점" }).waitFor();
  assert.equal(
    await page.evaluate(() =>
      sessionStorage.getItem("ssutime-desktop-draft-v1"),
    ),
    unchanged,
  );
  await inspect("restore-rejected");
  await page.unroute("**/api/journey/preferences");
  await page.locator("#open-saved").click();
  await page.locator("[data-delete]").waitFor();
  page.once("dialog", (dialog) => dialog.accept());
  await page.locator("[data-delete]").click();
  await page
    .locator("#saved-items")
    .filter({ hasText: "저장한 시간표가 없어요" })
    .waitFor();
  await inspect("saved-empty");
  await page.locator("#close-dialog").click();
  if (answer.plans.length > 1) {
    await page.locator('[data-plan="1"]').click();
    assert.equal(
      await page.locator('[data-plan="1"]').getAttribute("aria-pressed"),
      "true",
    );
  }
  await page.getByRole("link", { name: "조건 다시 고르기" }).click();
  await ready();
  assert(await page.locator('[name="time-mode"][value="early"]').isChecked());
  assert(await page.locator('[name="free-day"][value="4"]').isChecked());
  assert.equal(await page.locator("#goal-credits").inputValue(), "15");
  await page.goto(url + "/general.html");
  await ready();
  await page.locator("#general-auto").uncheck();
  assert(await page.locator("#general-keywords").isDisabled());
  assert(await page.locator("#general-keywords").isDisabled());
  await page.locator("#recommend-button").click();
  await page.waitForURL("**/results.html");
  await ready();
  assert.match(await page.locator(".big").textContent(), /12/);
  assert.match(await page.locator("#screen").textContent(), /3학점 부족/);
  await inspect("no-auto");
  await page.goto(url + "/basics.html");
  await ready();
  for (let i = 0; i < 5; i++) await choose(`[name="free-day"][value="${i}"]`);
  await page.locator("#hard-days").check();
  await page.goto(url + "/results.html");
  await ready();
  assert.equal(await page.locator(".event").count(), 0);
  assert.match(
    await page.locator("#screen").textContent(),
    /조건을 만족하는 조합이 없어요/,
  );
  await inspect("infeasible");
  await page.goto(url + "/basics.html");
  await ready();
  await page.locator("#hard-days").uncheck();
  await page.route("**/api/journey/recommend", (route) =>
    route.fulfill({
      status: 503,
      json: { detail: { message: "가짜 추천 오류" } },
    }),
  );
  await page.goto(url + "/results.html");
  await ready();
  assert.equal(await page.locator(".event").count(), 0);
  assert.match(
    await page.locator("#page-error").textContent(),
    /가짜 추천 오류/,
  );
  await inspect("error");
  await page.unroute("**/api/journey/recommend");
  await page.route("**/api/journey/recommend", (route) =>
    route.fulfill({ json: {} }),
  );
  await page.reload();
  await ready();
  assert.match(await page.locator("#page-error").textContent(), /추천 응답/);
  assert.equal(await page.locator(".event").count(), 0);
  await page.unroute("**/api/journey/recommend");
  // Other sessions cannot restore a previous user's selection draft.
  await page.setViewportSize({ width: 1280, height: 900 });
  for (const name of [
    "index",
    "login",
    "courses",
    "basics",
    "needs",
    "general",
    "results",
  ]) {
    await page.goto(url + (name === "index" ? "/" : "/" + name + ".html"));
    await ready();
    await inspect(name + "-1280");
  }
  const other = await browser.newContext(),
    second = await other.newPage();
  await second.goto(url + "/results.html");
  await second.waitForURL("**/login.html");
  await second.waitForFunction(() => document.body.dataset.ready === "true");
  await second.locator("#demo-login").click();
  await second.waitForURL("**/courses.html");
  await second.waitForFunction(() => document.body.dataset.ready === "true");
  await second.evaluate(
    (old) =>
      sessionStorage.setItem("ssutime-desktop-draft-v1", JSON.stringify(old)),
    before,
  );
  await second.reload();
  await second.waitForFunction(() => document.body.dataset.ready === "true");
  assert.equal(
    await second.locator("#selected-credits").textContent(),
    "0학점",
  );
  await other.close();
  // School UI is fake and stays blocked until actual course/eligibility connection exists.
  await page.route("**/api/auth/me", async (route) => {
    const response = await route.fetch();
    const value = await response.json();
    value.academicSetup.enabled = true;
    value.user = { ...value.user, mode: "usaint" };
    await route.fulfill({ response, json: value });
  });
  await page.route("**/api/journey/bootstrap", (route) =>
    route.fulfill({
      json: {
        mode: "usaint",
        student: { name: "가짜 학교 응답" },
        catalog: [],
        catalogConnected: false,
        message: "가짜 응답 · 실제 목록 연결 준비",
      },
    }),
  );
  await page.goto(url + "/courses.html");
  await ready();
  assert.equal(await page.locator("[data-course]").count(), 0);
  assert.match(await page.locator("#screen").textContent(), /다시 시도/);
  await inspect("school-pending");
  await page.goto(url + "/login.html");
  await ready();
  await page.locator("#student-id").fill("20260001");
  await page.locator("#school-password").fill("FAKE_UI_PASSWORD_ONLY");
  page.once("dialog", (dialog) => dialog.accept());
  await page.locator("#school-submit").click();
  await page
    .locator("#page-error")
    .filter({ hasText: "가짜 학교 인증 실패" })
    .waitFor();
  assert.equal(schoolCalls, 1);
  assert.equal(await page.locator("#school-password").inputValue(), "");
  assert(
    !(await page.evaluate(() =>
      JSON.stringify(sessionStorage).includes("FAKE_UI_PASSWORD_ONLY"),
    )),
  );
  await page.unroute("**/api/auth/me");
  await page.unroute("**/api/journey/bootstrap");
  await page.goto(url + "/courses.html");
  await ready();
  await page.locator("#session-menu").click();
  await page.locator("#detail-dialog").waitFor();
  await page.locator("#logout").click();
  await page.waitForURL("**/login.html");
  await ready();
  assert.equal(
    await page.evaluate(() =>
      sessionStorage.getItem("ssutime-desktop-draft-v1"),
    ),
    null,
  );
  for (const path of [
    "reviews.html",
    "mapping.html",
    "system.html",
    "academic.html",
  ])
    assert.equal((await page.request.get(url + "/" + path)).status(), 404);
  assert.deepEqual(errors, []);
  console.log(
    `Desktop journey passed ${states} accessibility states: 6-screen flow (7 entry routes), drafts, sample courses/computed electives, conditional settings, constraints, explanations, PNG, failures, owner separation and mock school gating. No real school requests.`,
  );
} finally {
  await browser.close();
}
