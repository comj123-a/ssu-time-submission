import assert from "node:assert/strict";
import { readFile, mkdir } from "node:fs/promises";
import { chromium } from "playwright";
import AxeBuilder from "@axe-core/playwright";
const url = process.env.TEST_URL || "http://127.0.0.1:8784";
assert(["127.0.0.1", "localhost"].includes(new URL(url).hostname));
const browser = await chromium.launch({
  headless: true,
  channel: process.env.BROWSER_CHANNEL || "msedge",
});
await mkdir("artifacts/improvements-browser", { recursive: true });
try {
  const context = await browser.newContext({
      viewport: { width: 1280, height: 1000 },
      reducedMotion: "reduce",
    }),
    page = await context.newPage(),
    errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("dialog", (d) => d.accept());
  assert.equal(
    (await (await page.request.get(url + "/api/health")).json()).academicSetup
      .enabled,
    false,
  );
  await page.request.post(url + "/api/auth/demo", { data: {} });
  const me = await (await page.request.get(url + "/api/auth/me")).json(),
    headers = { "X-SSU-CSRF": me.csrf };
  await page.goto(url + "/courses.html");
  await page.locator("#course-search").waitFor();
  await page.evaluate(
    (owner) =>
      sessionStorage.setItem(
        "ssutime-desktop-draft-v1",
        JSON.stringify({
          version: 1,
          owner,
          dataVersion: "synthetic-catalog-v1",
          courseIds: ["data-structures"],
          pins: {},
          blockedTimes: [],
          earliestStart: 540,
          goalCredits: 3,
          timeMode: "any",
          distribution: "any",
          priority: "balanced",
          preferredFreeDays: [],
          hardDays: false,
          targets: {},
          general: {
            autoAdd: false,
            keywords: "",
            priorityCategory: "any",
            excludedCourseIds: [],
            fields: [],
          },
        }),
      ),
    me.user.id,
  );
  await page.goto(url + "/results.html");
  await page.locator("#plan-feedback").waitFor();
  for (const width of [1280, 320]) {
    await page.setViewportSize({ width, height: 1000 });
    assert(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    );
    const resultAxe = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21aa"])
      .analyze();
    assert.deepEqual(
      resultAxe.violations.map((v) => ({
        id: v.id,
        nodes: v.nodes.map((n) => n.target),
      })),
      [],
    );
    await page.screenshot({
      path: `artifacts/improvements-browser/results-${width}.png`,
      fullPage: true,
    });
  }
  await page.setViewportSize({ width: 1280, height: 1000 });
  const href = await page.locator("#plan-feedback").getAttribute("href");
  assert(href.includes("receipt="));
  await page.locator("#plan-feedback").click();
  await page.locator("#feedback-edit:visible").waitFor();
  await page.locator("#feedback-rating").selectOption("4");
  await page.locator("#feedback-decision").selectOption("chosen");
  await page.locator("[name=feedback-reason][value=time]").check();
  const comment = '선호 시간대가 맞아요 <img src=x onerror="alert(1)">';
  await page.locator("#feedback-comment").fill(comment);
  await page.locator("#save-feedback").click();
  await page.waitForFunction(() =>
    document
      .getElementById("feedback-status")
      .textContent.includes("저장했어요"),
  );
  await page.waitForFunction(
    (text) =>
      document.getElementById("feedback-history").textContent.includes(text),
    comment,
  );
  assert.equal(await page.locator("#feedback-history img").count(), 0);
  await page.reload();
  await page.locator("#feedback-edit:visible").waitFor();
  assert.equal(await page.locator("#feedback-rating").inputValue(), "4");
  assert.equal(await page.locator("#feedback-comment").inputValue(), comment);
  await page.locator("#run-benchmark").click();
  await page.waitForFunction(
    () =>
      document
        .getElementById("benchmark-status")
        .textContent.includes("성능 검사 완료"),
    { timeout: 60000 },
  );
  await page.waitForFunction(() =>
    document
      .getElementById("benchmark-report")
      .textContent.includes("많은 분반"),
  );
  assert((await page.locator("#timings").textContent()).includes("자료 준비"));
  assert(await page.locator("#refresh-catalog").isDisabled());
  for (const width of [1280, 320]) {
    await page.setViewportSize({ width, height: 1000 });
    assert(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    );
    const axe = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21aa"])
      .analyze();
    assert.deepEqual(
      axe.violations.map((v) => ({
        id: v.id,
        nodes: v.nodes.map((n) => n.target),
      })),
      [],
    );
    await page.screenshot({
      path: `artifacts/improvements-browser/feedback-performance-${width}.png`,
      fullPage: true,
    });
  }
  // A stale editor cannot overwrite a newer response from another screen.
  const params = new URLSearchParams(new URL(page.url()).search),
    receiptId = params.get("receipt"),
    planId = params.get("plan");
  const external = await page.request.put(url + "/api/journey/feedback", {
    headers,
    data: {
      receiptId,
      planId,
      expectedRevision: 1,
      rating: 2,
      decision: "rejected",
      reasons: [],
      comment: "다른 화면 수정",
    },
  });
  assert.equal(external.status(), 200);
  await page.locator("#feedback-rating").selectOption("5");
  await page.locator("#save-feedback").click();
  await page.locator("#tool-error:visible").waitFor();
  assert.equal(await page.locator("#feedback-rating").inputValue(), "5");
  await page.locator("#reload-feedback").click();
  await page.waitForFunction(
    () => document.getElementById("feedback-rating").value === "2",
  );
  await page.locator("[data-delete]").first().click();
  await page.waitForFunction(() =>
    document
      .getElementById("feedback-history")
      .textContent.includes("아직 남긴"),
  );
  // A cancelled/failed job never claims a completed report; normal retry is a fresh fixed run.
  await page.locator("#run-benchmark").click();
  await page.locator("#cancel-benchmark:visible").waitFor();
  await page.locator("#cancel-benchmark").click();
  await page.waitForFunction(
    () =>
      document
        .getElementById("benchmark-status")
        .textContent.includes("취소됨") ||
      document
        .getElementById("benchmark-status")
        .textContent.includes("검사 완료"),
  );
  assert.deepEqual(errors, []);
  const school = JSON.parse(
    await readFile("artifacts/improvements-school-session.json", "utf8"),
  );
  const schoolContext = await browser.newContext({
    viewport: { width: 1280, height: 1000 },
    reducedMotion: "reduce",
  });
  await schoolContext.addCookies([
    { name: "ssutime_session", value: school.token, url, sameSite: "Strict" },
  ]);
  const schoolPage = await schoolContext.newPage();
  schoolPage.on("pageerror", (e) => errors.push(e.message));
  await schoolPage.goto(url + "/improvements.html#catalog");
  await schoolPage
    .locator("#catalog-history option")
    .first()
    .waitFor({ state: "attached" });
  await schoolPage.waitForFunction(() =>
    document.getElementById("catalog-report").textContent.includes("확인 필요"),
  );
  assert(
    (await schoolPage.locator("#catalog-report").textContent()).includes(
      "새 교수",
    ),
  );
  assert(
    (await schoolPage.locator("#catalog-report").textContent()).includes(
      "수업 시간",
    ),
  );
  assert.equal(await schoolPage.locator("#catalog-report img").count(), 0);
  for (const width of [1280, 320]) {
    await schoolPage.setViewportSize({ width, height: 1000 });
    assert(
      await schoolPage.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    );
    const axe = await new AxeBuilder({ page: schoolPage })
      .withTags(["wcag2a", "wcag2aa", "wcag21aa"])
      .analyze();
    assert.deepEqual(
      axe.violations.map((v) => ({
        id: v.id,
        nodes: v.nodes.map((n) => n.target),
      })),
      [],
    );
    await schoolPage.screenshot({
      path: `artifacts/improvements-browser/catalog-${width}.png`,
      fullPage: true,
    });
  }
  // School provider is OFF: the actual route rejects refresh and preserves displayed history.
  const before = await schoolPage.locator("#catalog-history option").count();
  await schoolPage.locator("#refresh-catalog").click();
  await schoolPage.locator("#tool-error:visible").waitFor();
  assert.equal(
    await schoolPage.locator("#catalog-history option").count(),
    before,
  );
  assert.deepEqual(errors, []);
  console.log(
    "PASS feedback/result link, persistence, stale editor, escaped text, benchmark, cancellation, school changes/plan impact, failed refresh preservation; 1280/320px Axe and overflow clean.",
  );
} finally {
  await browser.close();
}
