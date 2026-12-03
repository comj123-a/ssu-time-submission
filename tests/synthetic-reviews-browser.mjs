// Real local API/model-backed fixture. Fresh browser context; no school cookies or API mocking.
import assert from "node:assert/strict";
import { chromium } from "playwright";
import AxeBuilder from "@axe-core/playwright";

const url = "http://127.0.0.1:8768";
const browser = await chromium.launch({
  headless: true,
  ...(process.env.BROWSER_CHANNEL
    ? { channel: process.env.BROWSER_CHANNEL }
    : {}),
});
let states = 0;
try {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1040 },
    reducedMotion: "reduce",
  });
  const page = await context.newPage(),
    errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.route("**/*", (route) => {
    const target = new URL(route.request().url());
    assert.equal(target.origin, url, "no external network in fixture test");
    assert(
      !target.pathname.startsWith("/api/journey/prepare-"),
      "no native course lookup",
    );
    assert.notEqual(target.pathname, "/api/auth/usaint", "no school login");
    return route.continue();
  });
  const ready = () =>
    page.waitForFunction(() => document.body.dataset.ready === "true");
  const inspect = async () => {
    assert.deepEqual(
      (
        await new AxeBuilder({ page })
          .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
          .analyze()
      ).violations,
      [],
    );
    states++;
  };
  await page.goto(url + "/login.html");
  await ready();
  await page.locator("#demo-login").click();
  await page.waitForURL("**/courses.html");
  await ready();
  const bootstrap = await (
    await context.request.get(url + "/api/journey/bootstrap")
  ).json();
  assert.equal(bootstrap.analyzer, "sbert-hybrid");
  assert.equal(bootstrap.mode, "sample");
  for (const name of ["가상 컴퓨터기초", "가상 웹프로그래밍"]) {
    await page.locator("#course-search").fill(name);
    await page
      .getByRole("button", { name: name + " 담기", exact: true })
      .click();
  }
  await inspect();
  await page.locator("#courses-next").click();
  await page.waitForURL("**/basics.html");
  await ready();
  await page.locator("#goal-credits").fill("6");
  await page.locator('[name="time-mode"][value="any"]').check();
  await page.locator('[name="distribution"][value="any"]').check();
  await inspect();
  await page.getByRole("button", { name: "수업 취향 고르기" }).click();
  await page.waitForURL("**/needs.html");
  await ready();
  await page.locator('[name="assignment"][value="0.15"]').check();
  await page.locator('[data-priority="assignment"]').click();
  await page.locator('[name="recommend-priority"][value="taste"]').check();
  await inspect();
  await page.getByRole("button", { name: "교양 설정하기" }).click();
  await page.waitForURL("**/general.html");
  await ready();
  await page.locator("#general-auto").uncheck();
  await inspect();
  const receive = page.waitForResponse((r) =>
    r.url().endsWith("/api/journey/recommend"),
  );
  await page.locator("#recommend-button").click();
  await page.waitForURL("**/results.html");
  await ready();
  const low = await (await receive).json();
  assert.equal(low.meta.syntheticReviewDemo, true);
  assert.equal(low.meta.sample, true);
  assert.equal(low.meta.academicConnected, false);
  assert.equal(low.meta.embeddingsConnected, true);
  assert(low.plans[0].sections.some((s) => s.id === "synthetic-web-A"));
  assert(
    await page
      .getByText("가상 강의평 · CPU SBERT 혼합 분석", { exact: false })
      .count(),
  );
  await inspect();
  await page.screenshot({
    path: "artifacts/synthetic-reviews-low.png",
    fullPage: true,
  });
  await page.locator("#reasons-button").click();
  await inspect();
  await page.locator("#detail-dialog").evaluate((d) => d.close());
  await page.goto(url + "/needs.html");
  await ready();
  await page.locator('[name="assignment"][value="0.85"]').check();
  await page.getByRole("button", { name: "교양 설정하기" }).click();
  await page.waitForURL("**/general.html");
  await ready();
  const receiveHigh = page.waitForResponse((r) =>
    r.url().endsWith("/api/journey/recommend"),
  );
  await page.locator("#recommend-button").click();
  await page.waitForURL("**/results.html");
  await ready();
  const high = await (await receiveHigh).json();
  assert(high.plans[0].sections.some((s) => s.id === "synthetic-web-B"));
  assert.notEqual(low.plans[0].id, high.plans[0].id);
  assert.equal(
    low.meta.analysisId,
    high.meta.analysisId,
    "same stored vectors reused",
  );
  assert(high.meta.reviewAnalysis.cached);
  await inspect();
  await page.screenshot({
    path: "artifacts/synthetic-reviews-high.png",
    fullPage: true,
  });
  await page.locator("#save-timetable").click();
  await page.locator("#save-name").fill("가상 강의평 브라우저 검증");
  await page.locator("#save-conditions").check();
  await page.locator("#save-submit").click();
  await page.getByText("로컬 저장을 완료했어요.", { exact: true }).waitFor();
  await inspect();
  assert.deepEqual(errors, []);
  console.log(
    JSON.stringify({
      ok: true,
      accessibilityStates: states,
      storedAnalysisReused: true,
      needsChangedProfessor: true,
      realAccuracyMeasured: false,
    }),
  );
  await context.close();
} finally {
  await browser.close();
}
