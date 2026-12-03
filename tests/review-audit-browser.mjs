import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { chromium } from "playwright";
import AxeBuilder from "@axe-core/playwright";
const url = process.env.TEST_URL || "http://127.0.0.1:8784";
const target = new URL(url);
assert(
  target.protocol === "http:" &&
    ["127.0.0.1", "localhost"].includes(target.hostname),
);
const browser = await chromium.launch({
  headless: true,
  ...(process.env.BROWSER_CHANNEL
    ? { channel: process.env.BROWSER_CHANNEL }
    : {}),
});
await mkdir("artifacts/review-audit-browser", { recursive: true });
try {
  const context = await browser.newContext({
    viewport: { width: 1280, height: 1000 },
    reducedMotion: "reduce",
  });
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const health = await (await page.request.get(url + "/api/health")).json();
  assert.equal(health.academicSetup.enabled, false);
  assert.equal(
    (await page.request.post(url + "/api/auth/demo", { data: {} })).status(),
    200,
  );
  const original = await (
    await page.request.get(url + "/api/journey/review-audit")
  ).json();
  const section = original.sections.find(
    (s) => s.automatic.assignment.value === 0.1,
  );
  assert(section);
  await page.goto(url + "/review-audit.html");
  await page.locator("#audit-content:visible").waitFor();
  await page.locator("#audit-section").selectOption(section.id);
  const selectedClass = page.locator("#audit-section option:checked");
  assert.match(await selectedClass.textContent(), /분반/);
  assert(!(await selectedClass.textContent()).includes(section.id));
  assert.equal(await page.locator("#audit-source").isEnabled(), true);
  assert.equal(await page.locator("#audit-quote").isDisabled(), true);
  assert.match(
    await page.locator("#audit-source option").first().textContent(),
    /^강의평 1$/,
  );
  await page.locator("#audit-feature").selectOption("assignment");
  await page.locator("#audit-level").selectOption("high");
  const reason = '검수 원문 확인 <img src=x onerror="alert(1)">';
  await page.locator("#audit-reason").fill(reason);
  // Editing another attribute and returning must not discard the pending draft.
  await page.locator("#audit-feature").selectOption("exam");
  await page.locator("#audit-feature").selectOption("assignment");
  assert.equal(await page.locator("#audit-reason").inputValue(), reason);
  assert.equal(await page.locator("#audit-level").inputValue(), "high");
  const saved = page.waitForResponse(
    (r) =>
      r.url().endsWith("/api/journey/review-audit") &&
      r.request().method() === "PUT",
  );
  await page.locator("#audit-save").click();
  assert.equal((await saved).status(), 200);
  await page.waitForFunction(() =>
    document.getElementById("audit-status").textContent.includes("적용했어요"),
  );
  assert.equal(await page.locator("#audit-history img").count(), 0);
  assert((await page.locator("#audit-history").textContent()).includes(reason));
  const row = page.locator("#audit-values tr").filter({ hasText: "과제량" });
  assert((await row.textContent()).includes("직접 검수"));
  assert.match(await selectedClass.textContent(), /직접 검수 1항목/);
  const axe = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
    .analyze();
  assert.deepEqual(
    axe.violations.map((v) => ({
      id: v.id,
      nodes: v.nodes.map((n) => n.target),
    })),
    [],
  );
  await page.screenshot({
    path: "artifacts/review-audit-browser/desktop.png",
    fullPage: true,
  });
  await page.setViewportSize({ width: 390, height: 844 });
  assert(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  );
  await page.screenshot({
    path: "artifacts/review-audit-browser/mobile.png",
    fullPage: true,
  });
  await page.reload();
  await page.locator("#audit-content:visible").waitFor();
  await page.locator("#audit-section").selectOption(section.id);
  assert.equal(await page.locator("#audit-level").inputValue(), "high");
  await page.locator("#audit-level").selectOption("automatic");
  const restored = page.waitForResponse(
    (r) =>
      r.url().endsWith("/api/journey/review-audit") &&
      r.request().method() === "PUT",
  );
  await page.locator("#audit-save").click();
  assert.equal((await restored).status(), 200);
  await page.waitForFunction(() =>
    document.getElementById("audit-status").textContent.includes("적용했어요"),
  );
  const current = await (
    await page.request.get(url + "/api/journey/review-audit")
  ).json();
  assert.equal(current.state.changes.length, 0);
  assert.equal(
    current.sections.find((s) => s.id === section.id).effective.assignment
      .value,
    0.1,
  );
  assert.deepEqual(errors, []);
  console.log(
    "Review audit browser: existing-data edit, pending draft, persistence, XSS escaping, restore, desktop/mobile and Axe passed.",
  );
} finally {
  await browser.close();
}
