import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { chromium } from "playwright";
import AxeBuilder from "@axe-core/playwright";
const url = process.env.TEST_URL || "http://127.0.0.1:8784";
assert(["127.0.0.1", "localhost"].includes(new URL(url).hostname));
const browser = await chromium.launch({
  headless: true,
  ...(process.env.BROWSER_CHANNEL
    ? { channel: process.env.BROWSER_CHANNEL }
    : {}),
});
await mkdir("artifacts/result-insights", { recursive: true });
try {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1040 },
    reducedMotion: "reduce",
  });
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const health = await (await page.request.get(url + "/api/health")).json();
  assert.equal(health.academicSetup.enabled, false);
  await page.request.post(url + "/api/auth/demo", { data: {} });
  const me = await (await page.request.get(url + "/api/auth/me")).json();
  const boot = await (
    await page.request.get(url + "/api/journey/bootstrap")
  ).json();
  const targets = Object.fromEntries(
    [
      "assignment",
      "teamwork",
      "exam",
      "difficulty",
      "grading",
      "attendance",
      "atmosphere",
    ].map((k) => [k, { value: k === "assignment" ? 0.15 : null, weight: 1 }]),
  );
  const draft = {
    version: 1,
    owner: me.user.id,
    dataVersion: boot.dataVersion,
    courseIds: ["data-structures", "architecture", "web-programming"],
    pins: {},
    blockedTimes: [],
    earliestStart: 540,
    goalCredits: 9,
    timeMode: "any",
    distribution: "any",
    priority: "taste",
    preferredFreeDays: [],
    hardDays: false,
    targets,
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
  const count = await page.locator("[data-plan]").count();
  assert.equal(count, 3);
  assert.equal(await page.locator("[data-compare-plan]").count(), count);
  const evidenceRow = page.getByRole("row").filter({
    has: page.getByRole("rowheader", { name: "직접 선택 과목의 강의평 근거" }),
  });
  for (const cell of await evidenceRow.getByRole("cell").all()) {
    assert.match(await cell.textContent(), /\d+\/3과목/);
    assert.doesNotMatch(await cell.textContent(), /%/);
  }
  assert.equal(
    await page.locator(".result-at-glance .big").textContent(),
    "9학점",
  );
  await page.getByRole("button", { name: "이 안의 강의평 근거" }).click();
  await page.getByRole("heading", { name: "A안 취향 근거" }).waitFor();
  await page.locator("#close-dialog").click();
  await page.locator('[data-compare-plan="1"]').click();
  assert.match(
    await page.locator(".plan-credit-line").textContent(),
    /9학점.*직접 선택 9학점 \+ 자동 교양 0학점/,
  );
  assert.doesNotMatch(
    await page.locator(".plan-overview").textContent(),
    /강의평 근거 부족/,
  );
  assert.equal(
    await page.locator('[data-plan="1"]').getAttribute("aria-pressed"),
    "true",
  );
  await page.locator('[data-compare-plan="0"]').click();
  await page.getByRole("button", { name: "B안 취향 근거 보기" }).click();
  await page.getByRole("heading", { name: "B안 취향 근거" }).waitFor();
  assert.match(
    await page.locator(".plan-evidence-summary").textContent(),
    /선택 항목의 근거 확인 \d+%/,
  );
  const basis = page.locator(".plan-evidence-course");
  assert.equal(await basis.count(), draft.courseIds.length);
  assert.match(await basis.first().textContent(), /희망 · 과제량 적음/);
  const storedEvidence = page.waitForRequest((r) =>
    r.url().endsWith("/api/journey/evidence"),
  );
  await basis
    .getByRole("button", { name: /강의평 근거 보기$/ })
    .first()
    .click();
  assert.equal((await storedEvidence).postDataJSON().evidenceSource, "stored");
  await page.locator(".plan-evidence-course .evidence-chain").first().waitFor();
  await page.locator("#close-dialog").click();
  assert.equal(
    await page.locator('[data-plan="0"]').getAttribute("aria-pressed"),
    "true",
  );
  await page.locator(".taste-editor summary").click();
  await page.locator("#compare-level").selectOption("0.85");
  await page.locator("#compare-important").check();
  const response = page.waitForResponse((r) =>
    r.url().endsWith("/api/journey/compare-taste"),
  );
  await page.locator("#compare-taste-submit").click();
  const changed = await response;
  assert.equal(changed.status(), 200);
  const measured = await changed.json();
  await page.locator("#taste-delta-title").waitFor();
  assert.match(
    await page.locator(".taste-delta").textContent(),
    /변경 후 취향/,
  );
  assert(
    (await page.locator(".taste-delta").textContent()).includes(
      `${measured.beforeReevaluated.metrics.observedFit}점`,
    ),
  );
  assert(
    (await page.locator(".taste-delta").textContent()).includes(
      `${measured.result.plans[0].metrics.observedFit}점`,
    ),
  );
  const stored = await page.evaluate(() =>
    JSON.parse(sessionStorage.getItem("ssutime-desktop-draft-v1")),
  );
  assert.deepEqual(stored.targets.assignment, { value: 0.85, weight: 3 });
  assert.deepEqual(stored.courseIds, draft.courseIds);
  assert.deepEqual(stored.pins, {});
  assert.equal(await page.locator("#save-timetable").isEnabled(), true);
  const inspect = async (name) => {
    const report = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    assert.deepEqual(
      report.violations.map((v) => ({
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
      name + " overflow",
    );
    await page.screenshot({
      path: `artifacts/result-insights/${name}.png`,
      fullPage: true,
    });
  };
  await inspect("comparison-desktop");
  await page.locator(".event").first().click();
  await page
    .getByRole("button", { name: "강의평 근거 보기", exact: true })
    .click();
  await page.locator(".evidence-chain").first().waitFor();
  assert.match(
    await page.locator(".review-evidence").textContent(),
    /규칙 분석/,
  );
  assert.equal(
    await page
      .locator(".evidence-chain")
      .first()
      .locator(":scope > li")
      .count(),
    4,
  );
  await inspect("evidence-desktop");
  await page.setViewportSize({ width: 390, height: 844 });
  await page
    .locator(".evidence-chain")
    .first()
    .locator("li")
    .nth(1)
    .scrollIntoViewIfNeeded();
  await inspect("evidence-mobile");
  await page.screenshot({
    path: "artifacts/result-insights/evidence-mobile-viewport.png",
  });
  await page.locator("#close-dialog").click();
  await inspect("comparison-mobile");
  assert(
    await page
      .locator(".plan-comparison tbody tr")
      .first()
      .locator("td")
      .evaluateAll((cells) =>
        cells.every(
          (cell) =>
            getComputedStyle(cell).whiteSpace === "normal" &&
            cell.scrollWidth <= cell.clientWidth + 1,
        ),
      ),
  );
  await page.setViewportSize({ width: 1440, height: 1040 });
  // Failed request keeps the old timetable and committed taste, and can be retried.
  await page.locator(".taste-editor summary").click();
  await page.locator("#compare-level").selectOption("0.15");
  const previous = await page.evaluate(() =>
    sessionStorage.getItem("ssutime-desktop-draft-v1"),
  );
  await page.route("**/api/journey/compare-taste", (r) =>
    r.fulfill({
      status: 503,
      json: { detail: { message: "가상 테스트 오류" } },
    }),
  );
  await page.locator("#compare-taste-submit").click();
  await page
    .locator("#taste-compare-status")
    .filter({ hasText: "가상 테스트 오류" })
    .waitFor();
  assert.equal(
    await page.evaluate(() =>
      sessionStorage.getItem("ssutime-desktop-draft-v1"),
    ),
    previous,
  );
  assert.equal(await page.locator("#compare-level").inputValue(), "0.15");
  assert.equal(await page.locator("#compare-taste-submit").isEnabled(), true);
  await page.unroute("**/api/journey/compare-taste");
  await page.locator("#compare-level").selectOption("any");
  assert.equal(await page.locator("#compare-important").isDisabled(), true);
  const neutralResponse = page.waitForResponse((r) =>
    r.url().endsWith("/api/journey/compare-taste"),
  );
  await page.locator("#compare-taste-submit").click();
  assert.equal((await neutralResponse).status(), 200);
  await page
    .locator(".taste-delta")
    .filter({ hasText: "차이를 계산하지 않았어요" })
    .waitFor();
  assert.equal(await page.locator("#save-timetable").isEnabled(), true);
  // Closing the comparison leaves the applied preference intact.
  await page.locator("#clear-taste-comparison").click();
  assert.equal(await page.locator(".taste-delta").count(), 0);
  const final = await page.evaluate(() =>
    JSON.parse(sessionStorage.getItem("ssutime-desktop-draft-v1")),
  );
  assert.equal(final.targets.assignment.value, null);
  const allStorage = await page.evaluate(() => JSON.stringify(sessionStorage));
  assert(!allStorage.includes("과제가 상당한 분량"));
  await page.goto(url + "/courses.html");
  await page
    .getByRole("button", { name: "저장한 시간표·조건", exact: true })
    .click();
  await page
    .getByRole("heading", { name: "저장한 시간표·조건", exact: true })
    .waitFor();
  await page.locator("#close-dialog").click();
  const term = { year: 2026, semester: "2" };
  await page.route("**/api/journey/bootstrap", (route) =>
    route.fulfill({
      json: {
        ...boot,
        dataVersion: "new-school-list",
        mode: "usaint",
        schoolCatalog: { term, planningOnly: true },
      },
    }),
  );
  const saved = {
    name: "목록 버전 변경 검증",
    payload: measured.request,
    meta: { dataVersion: "old-school-list", term },
    plan: { credits: 9 },
  };
  await page.route("**/api/journey/plans", (route) =>
    route.fulfill({ json: { items: [saved] } }),
  );
  const openSaved = async () => {
    await page
      .getByRole("button", { name: "저장한 시간표·조건", exact: true })
      .click();
    await page
      .getByRole("button", { name: "이 조건 다시 사용", exact: true })
      .click();
  };
  await page.reload();
  saved.meta.term = { ...term, semester: "1" };
  await openSaved();
  await page
    .locator("#page-error")
    .filter({ hasText: "저장한 학기" })
    .waitFor();
  saved.meta.term = term;
  await openSaved();
  await page.waitForURL("**/basics.html");
  assert.equal(await page.locator("#goal-credits").inputValue(), "9");

  assert.deepEqual(errors, []);
  console.log(
    "Result insights browser: live taste recalculation, comparison selection, source chain, missing evidence, error preservation, desktop/mobile and Axe passed.",
  );
} finally {
  await browser.close();
}
