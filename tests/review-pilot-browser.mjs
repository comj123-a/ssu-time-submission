import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { chromium } from "playwright";
import AxeBuilder from "@axe-core/playwright";

const url = process.env.TEST_URL || "http://127.0.0.1:8771";
const target = new URL(url);
assert(
  target.protocol === "http:" &&
    ["127.0.0.1", "localhost"].includes(target.hostname),
);
const browser = await chromium.launch({
  headless: true,
  channel: process.env.BROWSER_CHANNEL || "msedge",
});
try {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1040 },
  });
  const page = await context.newPage(),
    errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const me = await (await page.request.get(url + "/api/auth/me")).json();
  assert.equal(
    me.privateReviewPilot,
    true,
    "Only a separate private pilot server is allowed",
  );
  const ready = () =>
    page.waitForFunction(() => document.body.dataset.ready === "true");
  await page.goto(url);
  await ready();
  assert(await page.locator("#school-login").isHidden());
  await page.getByRole("button", { name: "제공 자료로 검수하기" }).click();
  await page.waitForURL("**/courses.html");
  await ready();
  const bootstrap = await (
    await page.request.get(url + "/api/journey/bootstrap")
  ).json();
  assert.equal(bootstrap.privateReviewPilot, true);
  assert.equal(bootstrap.catalog.length, 1);
  const course = bootstrap.catalog[0];
  await page.locator("#course-search").fill(course.name);
  await page.locator('[data-course="' + course.id + '"]').click();
  await page.locator("#courses-next").click();
  await page.waitForURL("**/basics.html");
  await ready();
  await page.locator("#goal-credits").fill("3");
  await page.getByRole("button", { name: "수업 취향 고르기" }).click();
  await page.waitForURL("**/needs.html");
  await ready();
  for (const name of ["exam", "difficulty"]) {
    const input = page.locator('[name="' + name + '"][value="0.85"]');
    if (!(await input.isChecked())) await input.locator("..").click();
  }
  await page.getByRole("button", { name: "교양 설정하기" }).click();
  await page.waitForURL("**/general.html");
  await ready();
  const auto = page.locator("#general-auto");
  if (await auto.isChecked()) await auto.locator("..").click();
  const recommendation = page.waitForResponse((r) =>
    r.url().endsWith("/api/journey/recommend"),
  );
  await page.locator("#recommend-button").click();
  await page.waitForURL("**/results.html");
  await ready();
  const answer = await (await recommendation).json();
  assert.equal(
    answer.meta.reviewAnalysis.analysisStrategy,
    "embedding-retrieval-nli-v2",
  );
  assert.equal(await page.locator(".event").count(), 1);
  assert.match(
    await page.locator(".result-summary").textContent(),
    /사용자 제공 강의평 · 임베딩 검색 · 원문 근거 검증/,
  );
  await page.locator(".event").click();
  const response = page.waitForResponse((r) =>
    r.url().endsWith("/api/journey/evidence"),
  );
  await page.getByRole("button", { name: "강의평 근거 보기" }).click();
  const evidence = await (await response).json();
  assert.equal(evidence.meta.privateReviewPilot, true);
  assert.equal(evidence.meta.synthetic, false);
  assert.equal(evidence.meta.dimension, 384);
  await page.locator("blockquote").first().waitFor();
  const axe = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa"])
    .analyze();
  assert.deepEqual(
    axe.violations.map((v) => v.id),
    [],
  );
  await mkdir("data/private/review-pilots", { recursive: true });
  await page.screenshot({
    path: "data/private/review-pilots/browser-evidence.png",
    fullPage: true,
  });
  await page.locator("#close-dialog").click();
  await page.locator("#save-timetable").click();
  await page.locator("#save-name").fill("개인 강의평 연결 검수");
  await page.locator("#save-submit").click();
  await page.locator("#save-status").filter({ hasText: "완료" }).waitFor();
  assert.deepEqual(errors, []);
  console.log(
    JSON.stringify({
      ok: true,
      browserFlow: true,
      evidence: true,
      dimension: 384,
      save: true,
      pageErrors: 0,
    }),
  );
} finally {
  await browser.close();
}
