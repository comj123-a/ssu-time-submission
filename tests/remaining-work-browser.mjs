// Fictional API responses and a fresh browser only. No school login or real account data.
import assert from "node:assert/strict";
import { chromium } from "playwright";
import AxeBuilder from "@axe-core/playwright";
const url = process.env.TEST_URL || "http://127.0.0.1:8767";
const browser = await chromium.launch({
  headless: true,
  channel: process.env.BROWSER_CHANNEL || "msedge",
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
  let additions = [],
    version = "b".repeat(64),
    slowRelease,
    searches = 0;
  const catalog = () => [
    {
      id: "kept",
      name: "가상 유지 과목",
      credits: 3,
      category: "전공선택",
      eligible: true,
      hasGradeRecord: true,
      completionStatus: "uncertain",
    },
    {
      id: "completed",
      name: "가상 이수확정 과목",
      credits: 3,
      category: "전공선택",
      eligible: false,
      completionStatus: "completed",
    },
    ...additions,
  ];
  await page.addInitScript(() => {
    if (!sessionStorage.getItem("ssutime-desktop-draft-v1"))
      sessionStorage.setItem(
        "ssutime-desktop-draft-v1",
        JSON.stringify({
          version: 1,
          owner: "fake-owner",
          dataVersion: "a".repeat(64),
          courseIds: ["kept", "withdrawn"],
          goalCredits: 12,
          timeMode: "late",
          distribution: "compact",
          priority: "taste",
          preferredFreeDays: [4],
          hardDays: false,
          targets: { assignment: { value: 0.15, weight: 3 } },
          general: {
            autoAdd: true,
            keywords: "영화",
            priorityCategory: "any",
            excludedCourseIds: [],
          },
        }),
      );
  });
  await page.route("**/api/**", async (route) => {
    const req = route.request(),
      path = new URL(req.url()).pathname;
    const reply = (json) => route.fulfill({ json });
    if (path === "/api/auth/me")
      return reply({
        authenticated: true,
        csrf: "fake-csrf",
        user: { id: "fake-owner", mode: "usaint" },
      });
    if (path === "/api/journey/bootstrap")
      return reply({
        mode: "usaint",
        ready: true,
        dataVersion: version,
        analyzer: "rules",
        catalog: catalog(),
        student: { maxCredits: 30 },
        schoolCatalog: { live: true, enabled: true, termMismatch: false },
        academicPlanning: null,
        graduationAreas: [],
      });
    assert.equal(req.headers()["x-ssu-csrf"], "fake-csrf");
    if (path === "/api/journey/search-subjects") {
      searches++;
      const { query } = req.postDataJSON();
      assert.deepEqual(Object.keys(req.postDataJSON()), ["query"]);
      if (query === "실패 과목")
        return route.fulfill({
          status: 503,
          json: { detail: { message: "가상 조회 실패 · 선택은 유지" } },
        });
      if (query === "늦은 과목")
        await new Promise((resolve) => {
          slowRelease = resolve;
        });
      if (query === "새 과목") {
        additions = [
          {
            id: "new",
            name: "새 과목",
            credits: 3,
            category: "전공선택",
            eligible: true,
          },
        ];
        version = "c".repeat(64);
      }
      return reply({
        found: query === "새 과목",
        dataVersion: version,
        cached: false,
      });
    }
    if (path === "/api/journey/prepare-major")
      throw new Error("no unnecessary major lookup");
    throw new Error("unexpected API " + path);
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
  await page.goto(url + "/courses.html");
  await ready();
  assert.equal(await page.locator("#selected-count").textContent(), "1");
  await page.locator("#course-search").fill("가상");
  assert.equal(await page.locator('[data-course="kept"]').count(), 1);
  assert(await page.locator('[data-course="completed"]').isDisabled());
  assert.match(
    await page.locator('[data-course="completed"]').textContent(),
    /이수 완료/,
  );
  await inspect();
  await page.locator("#course-search").fill("실패 과목");
  await page
    .getByText("가상 조회 실패 · 선택은 유지", { exact: true })
    .waitFor();
  assert.equal(await page.locator("#selected-count").textContent(), "1");
  await inspect();
  await page.locator("#course-search").fill("늦은 과목");
  await page.waitForFunction(() =>
    document
      .querySelector("#course-status")
      .textContent.includes("찾고 있어요"),
  );
  while (!slowRelease) await new Promise((r) => setTimeout(r, 20));
  await page.locator("#course-search").fill("새 과목");
  await page.locator('[data-course="new"]').waitFor();
  slowRelease();
  await page.waitForFunction(
    () => !document.querySelector("#course-status").textContent,
  );
  assert.equal(await page.locator("#course-search").inputValue(), "새 과목");
  await page.locator('[data-course="new"]').click();
  await inspect();
  await page.locator("#courses-next").click();
  await page.waitForURL("**/basics.html");
  await ready();
  assert.equal(await page.locator("#goal-credits").inputValue(), "12");
  assert(await page.locator('[name="time-mode"][value="late"]').isChecked());
  assert(await page.locator('[name="free-day"][value="4"]').isChecked());
  await inspect();
  await page.getByRole("button", { name: "수업 취향 고르기" }).click();
  await page.waitForURL("**/needs.html");
  await ready();
  assert(await page.locator('[name="assignment"][value="0.15"]').isChecked());
  assert(
    (await page
      .locator('[data-priority="assignment"]')
      .getAttribute("aria-pressed")) === "true",
  );
  await inspect();
  const draft = await page.evaluate(() =>
    JSON.parse(sessionStorage.getItem("ssutime-desktop-draft-v1")),
  );
  assert.deepEqual(draft.courseIds, ["kept", "new"]);
  assert.equal(draft.general.keywords, "영화");
  assert.equal(searches, 3);
  assert.deepEqual(errors, []);
  await page.screenshot({
    path: "artifacts/remaining-work-needs.png",
    fullPage: true,
  });
  console.log(
    JSON.stringify({
      ok: true,
      accessibilityStates: states,
      unknownHistoryVisible: true,
      knownCompletionBlocked: true,
      staleDraftReconciled: true,
      searchFailureAndRacePreserveSelection: true,
    }),
  );
  await context.close();
} finally {
  await browser.close();
}
