import assert from "node:assert/strict";
import { mkdir, writeFile } from "node:fs/promises";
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
const fields = [
  "assignment",
  "teamwork",
  "exam",
  "difficulty",
  "grading",
  "attendance",
  "atmosphere",
];
const summary = { ok: false, transitions: 0, states: [], scenarios: [] };
await mkdir("artifacts/comparison-variants", { recursive: true });
try {
  const context = await browser.newContext({
    viewport: { width: 1280, height: 1000 },
    reducedMotion: "reduce",
  });
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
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
  const makeDraft = (changes = {}) => ({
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
      fields.map((k) => [k, { value: 0.15, weight: 1 }]),
    ),
    general: {
      autoAdd: false,
      keywords: "",
      priorityCategory: "any",
      excludedCourseIds: [],
      fields: [],
    },
    ...changes,
  });
  const load = async (draft) => {
    await page.goto(url + "/login.html");
    await page.evaluate(
      (d) =>
        sessionStorage.setItem("ssutime-desktop-draft-v1", JSON.stringify(d)),
      draft,
    );
    await page.goto(url + "/results.html");
    await page.waitForFunction(() => document.body.dataset.ready === "true");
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
      name + " overflow",
    );
    summary.states.push(name);
  };
  await load(makeDraft());
  for (const [index, feature] of [
    "grading",
    "teamwork",
    "exam",
    "difficulty",
    "attendance",
    "atmosphere",
    "assignment",
  ].entries()) {
    for (const level of [["0.85", "any", "0.5"][index % 3]]) {
      await page.locator(".taste-editor").evaluate((n) => (n.open = true));
      await page.locator("#compare-feature").selectOption(feature);
      await page.locator("#compare-level").selectOption(level);
      if (level !== "any") await page.locator("#compare-important").check();
      const next = page.waitForResponse((r) =>
        r.url().endsWith("/api/journey/compare-taste"),
      );
      await page.locator("#compare-taste-submit").click();
      const response = await next;
      assert.equal(response.status(), 200, await response.text());
      await page.locator("#taste-delta-title").waitFor();
      await page.waitForFunction(
        ({ feature, level }) => {
          const d = JSON.parse(
            sessionStorage.getItem("ssutime-desktop-draft-v1"),
          );
          return (
            d.targets[feature].value ===
            (level === "any" ? null : Number(level))
          );
        },
        { feature, level },
      );
      assert.equal(
        await page.locator("#compare-feature").inputValue(),
        feature,
        "After applying a non-assignment preference, keep that field selected",
      );
      assert.equal(await page.locator("#compare-level").inputValue(), level);
      assert.equal(await page.locator("#save-timetable").isEnabled(), true);
      summary.transitions++;
    }
  }
  summary.scenarios.push("all-seven-fields-repeated-edits-high-any-medium");
  await inspect("multiple-features");
  // Even a 200 response with broken metrics must not half-commit a preference.
  await page.locator(".taste-editor").evaluate((n) => (n.open = true));
  await page.locator("#compare-level").selectOption("0.15");
  const beforeMalformed = await page.evaluate(() =>
    sessionStorage.getItem("ssutime-desktop-draft-v1"),
  );
  await page.route("**/api/journey/compare-taste", async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    body.result.plans[0].metrics = null;
    await route.fulfill({ status: 200, json: body });
  });
  await page.locator("#compare-taste-submit").click();
  await page
    .locator("#taste-compare-status")
    .filter({ hasText: "비교 점수 응답" })
    .waitFor();
  assert.equal(
    await page.evaluate(() =>
      sessionStorage.getItem("ssutime-desktop-draft-v1"),
    ),
    beforeMalformed,
  );
  assert.equal(await page.locator("#save-timetable").isEnabled(), true);
  await page.unroute("**/api/journey/compare-taste");
  summary.scenarios.push("malformed-success-response-no-half-commit");
  // Save and restore the exact preference state after a sequence of comparisons.
  await page.locator("#save-timetable").click();
  await page.locator("#save-name").fill("반복 취향 비교 검증");
  await page.locator("#save-submit").click();
  await page.locator("#save-status").filter({ hasText: "완료" }).waitFor();
  const records = await (
    await page.request.get(url + "/api/journey/plans")
  ).json();
  assert.equal(records.items.length, 1);
  const currentDraft = JSON.parse(beforeMalformed);
  const normalized = Object.fromEntries(
    Object.entries(currentDraft.targets).map(([k, t]) => [
      k,
      { value: t.value, weight: t.value === null ? 0 : t.weight },
    ]),
  );
  assert.deepEqual(records.items[0].payload.preferences.targets, normalized);
  assert(!JSON.stringify(records.items[0]).includes('"quote"'));
  await page.locator("#close-dialog").click();
  await page.locator("#open-saved").click();
  await page.locator("#restore-preferences").click();
  await page.waitForURL("**/basics.html");
  const restored = await page.evaluate(() =>
    JSON.parse(sessionStorage.getItem("ssutime-desktop-draft-v1")),
  );
  assert.deepEqual(
    Object.fromEntries(
      Object.entries(restored.targets).map(([k, t]) => [
        k,
        { value: t.value, weight: t.value === null ? 0 : t.weight },
      ]),
    ),
    normalized,
  );
  summary.scenarios.push("save-restore-after-repeated-comparison");
  // One plan, unchanged combination, and no active preferences.
  await load(
    makeDraft({
      pins: { "data-structures": "ds-A" },
      targets: Object.fromEntries(
        fields.map((k) => [k, { value: null, weight: 1 }]),
      ),
    }),
  );
  assert.equal(await page.locator("[data-plan]").count(), 1);
  assert.equal(await page.locator("[data-compare-plan]").count(), 1);
  assert(
    !/null%|undefined|NaN/.test(
      await page.locator(".comparison-panel").textContent(),
    ),
  );
  assert.match(
    await page.locator(".comparison-panel").textContent(),
    /취향 미선택/,
  );
  await page.locator("#reasons-button").click();
  assert.match(
    await page.locator("#dialog-content").textContent(),
    /취향 미선택/,
  );
  await inspect("no-taste-score-details");
  await page.locator("#close-dialog").click();
  await page.locator(".taste-editor summary").click();
  await page.locator("#compare-feature").selectOption("teamwork");
  await page.locator("#compare-level").selectOption("0.85");
  const unchanged = page.waitForResponse((r) =>
    r.url().endsWith("/api/journey/compare-taste"),
  );
  await page.locator("#compare-taste-submit").click();
  assert.equal((await unchanged).status(), 200);
  await page
    .locator(".taste-delta")
    .filter({ hasText: "구성은 같아요" })
    .waitFor();
  assert.equal(await page.locator(".event-changed").count(), 0);
  summary.scenarios.push("one-plan-no-taste-unchanged-pinned");
  // Stale analysis must preserve the displayed results and committed input.
  const audit = await (
    await page.request.get(url + "/api/journey/review-audit")
  ).json();
  const edit = await page.request.put(url + "/api/journey/review-audit", {
    headers: { "X-SSU-CSRF": me.csrf },
    data: {
      analyzer: "rules",
      baseVersion: audit.state.baseVersion,
      expectedRevision: audit.state.revision,
      sectionId: "ds-A",
      feature: "teamwork",
      level: "unknown",
      reason: "검증 전용 보류",
    },
  });
  assert.equal(edit.status(), 200);
  await page.locator(".taste-editor").evaluate((n) => (n.open = true));
  await page.locator("#compare-level").selectOption("0.15");
  const previous = await page.evaluate(() =>
    sessionStorage.getItem("ssutime-desktop-draft-v1"),
  );
  const stale = page.waitForResponse((r) =>
    r.url().endsWith("/api/journey/compare-taste"),
  );
  await page.locator("#compare-taste-submit").click();
  assert.equal((await stale).status(), 409);
  await page
    .locator("#taste-compare-status")
    .filter({ hasText: "다시 추천" })
    .waitFor();
  assert.equal(
    await page.evaluate(() =>
      sessionStorage.getItem("ssutime-desktop-draft-v1"),
    ),
    previous,
  );
  assert.equal(await page.locator("#compare-taste-submit").isEnabled(), true);
  summary.scenarios.push("real-stale-analysis-conflict");
  await page.reload();
  await page.locator("#reasons-button").waitFor();
  await page.locator(".event").first().click();
  await page
    .getByRole("button", { name: "강의평 근거 보기", exact: true })
    .click();
  await page.locator(".evidence-chain").waitFor();
  assert.match(
    await page.locator(".evidence-chain").textContent(),
    /직접 검수/,
  );
  assert.match(
    await page.locator(".evidence-chain").textContent(),
    /확인된 적합도 없음/,
  );
  assert(
    !/항목 적합도 50점/.test(
      await page.locator(".evidence-chain").textContent(),
    ),
  );
  await inspect("manual-unknown-chain");
  await page.setViewportSize({ width: 320, height: 740 });
  await inspect("manual-unknown-chain-320");
  await page.locator("#close-dialog").click();
  await inspect("comparison-320");
  await page.setViewportSize({ width: 768, height: 1024 });
  await inspect("comparison-768");
  summary.scenarios.push("manual-unknown-not-a-factual-medium");
  // No result must not manufacture empty comparison columns.
  await load(makeDraft({ hardDays: true, preferredFreeDays: [0, 1, 2, 3, 4] }));
  assert.equal(await page.locator("[data-plan]").count(), 0);
  assert.equal(await page.locator(".comparison-panel").count(), 0);
  await inspect("no-plan");
  summary.scenarios.push("zero-plans");
  assert.deepEqual(errors, []);
  summary.ok = true;
} finally {
  await writeFile(
    "artifacts/comparison-variants/report.json",
    JSON.stringify(summary, null, 2),
  );
  await browser.close();
}
console.log(JSON.stringify(summary));
