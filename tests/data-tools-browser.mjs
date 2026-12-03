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
await mkdir("artifacts/data-tools-browser", { recursive: true });
try {
  const context = await browser.newContext({
      viewport: { width: 1280, height: 1000 },
    }),
    page = await context.newPage(),
    errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  assert.equal(
    (await (await page.request.get(url + "/api/health")).json()).academicSetup
      .enabled,
    false,
  );
  await page.request.post(url + "/api/auth/demo", { data: {} });
  const me = await (await page.request.get(url + "/api/auth/me")).json(),
    headers = { "X-SSU-CSRF": me.csrf };
  await page.goto(url + "/evaluation.html");
  await page.locator("#case option").first().waitFor({ state: "attached" });
  assert.equal(await page.locator("#case option").count(), 3);
  await page.locator("#ref-exam").selectOption("high");
  const saved = page.waitForResponse(
    (r) =>
      r.url().endsWith("/evaluation/reference") &&
      r.request().method() === "PUT",
  );
  await page.locator("#save-reference").click();
  assert.equal((await saved).status(), 200);
  await page.waitForFunction(() =>
    document.getElementById("tool-status").textContent.includes("저장했어요"),
  );
  await page.reload();
  await page.locator("#case option").first().waitFor({ state: "attached" });
  assert.equal(await page.locator("#ref-exam").inputValue(), "high");
  await page.locator("#run").click();
  console.log("Actual offline model evaluation started");
  await page.locator("#report-view:visible").waitFor({ timeout: 360000 });
  assert((await page.locator("#summary").textContent()).includes("21/21"));
  assert.equal(await page.locator("#summary tbody tr").count(), 2);
  assert.equal(await page.locator("#matrix tbody tr").count(), 6);
  const download = page.waitForEvent("download");
  await page.locator("#download-report").click();
  const file = await download;
  const report = JSON.parse(await readFile(await file.path(), "utf8"));
  assert.equal(report.caseCount, 3);
  assert.equal(report.labelsIndependentlyVerified, false);
  assert(!("snapshot" in report));
  console.log(
    "Actual offline model evaluation completed",
    JSON.stringify(
      Object.fromEntries(
        Object.entries(report.methods).map(([k, v]) => [k, v.overall]),
      ),
    ),
  );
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
      path: `artifacts/data-tools-browser/evaluation-${width}.png`,
      fullPage: true,
    });
  }
  await page.goto(url + "/backup.html");
  await page.waitForFunction(() =>
    document.getElementById("tool-status").textContent.includes("현재 계정"),
  );
  const backupDownload = page.waitForEvent("download");
  await page.locator("#export").click();
  const backupFile = await backupDownload;
  const backup = await readFile(await backupFile.path(), "utf8"),
    archive = JSON.parse(backup);
  assert(!("sessions" in archive.data));
  assert.equal(archive.data.evaluation_runs.length, 1);
  const originalReport = await (
    await page.request.get(url + "/api/journey/evaluation/reports")
  ).json();
  await page.request.delete(
    url + "/api/journey/evaluation/reports/" + originalReport.runs[0].id,
    { headers, data: {} },
  );
  await page.locator("#backup-file").setInputFiles({
    name: "backup.json",
    mimeType: "application/json",
    buffer: Buffer.from(backup),
  });
  await page.locator("#check-file").click();
  await page.locator("#preview:visible").waitFor();
  assert(
    (await page.locator("#preview-table").textContent()).includes("평가 결과"),
  );
  assert.equal(
    (
      await (
        await page.request.get(url + "/api/journey/evaluation/reports")
      ).json()
    ).runs.length,
    0,
  );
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
      path: `artifacts/data-tools-browser/backup-${width}.png`,
      fullPage: true,
    });
  }
  await page.locator("#restore").click();
  await page.waitForFunction(() =>
    document.getElementById("tool-status").textContent.includes("복원했어요"),
  );
  assert.equal(
    (
      await (
        await page.request.get(url + "/api/journey/evaluation/reports")
      ).json()
    ).runs.length,
    1,
  );
  await page.locator("#backup-file").setInputFiles({
    name: "broken.json",
    mimeType: "application/json",
    buffer: Buffer.from("{broken"),
  });
  await page.locator("#check-file").click();
  await page.locator("#tool-error:visible").waitFor();
  assert(await page.locator("#restore").isDisabled());
  assert((await page.locator("#tool-error").textContent()).includes("JSON"));
  assert.deepEqual(errors, []);
  console.log(
    "Data tools browser: reference persistence, actual model report, JSON exports, merge restore, malformed file, 320/1280px and Axe passed",
  );
} finally {
  await browser.close();
}
