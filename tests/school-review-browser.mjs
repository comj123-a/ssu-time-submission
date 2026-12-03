// Fictional API fixtures only. Never reads real sessions, reviews, or school data.
import assert from "node:assert/strict";
import { chromium } from "playwright";
import AxeBuilder from "@axe-core/playwright";

const url = process.env.TEST_URL || "http://127.0.0.1:8767";
const browser = await chromium.launch({
  headless: true,
  ...(process.env.BROWSER_CHANNEL
    ? { channel: process.env.BROWSER_CHANNEL }
    : {}),
});
let states = 0;
try {
  for (const coverage of [100, 50, 0, null]) {
    const context = await browser.newContext({
      viewport: { width: 1440, height: 1040 },
      reducedMotion: "reduce",
    });
    const page = await context.newPage(),
      errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    const version = "a".repeat(64);
    const catalog = [
      {
        id: "mock-major",
        name: "가상 전공",
        credits: 3,
        category: "전공선택",
        eligible: true,
        hasGradeRecord: false,
        sectionCount: 1,
      },
    ];
    const matches =
      coverage === null
        ? []
        : [
            {
              feature: "assignment",
              label: "과제량",
              wanted: 0.15,
              importance: 3,
              actual: coverage > 0 ? 0.1 : null,
              fit: coverage > 0 ? 95 : 50,
              support: coverage > 0 ? 1 : 0,
            },
            ...(coverage === 50
              ? [
                  {
                    feature: "teamwork",
                    label: "팀플",
                    wanted: 0.15,
                    importance: 3,
                    actual: null,
                    fit: 50,
                    support: 0,
                  },
                ]
              : []),
          ];
    await page.addInitScript(
      ({ version, coverage }) => {
        sessionStorage.setItem(
          "ssutime-desktop-draft-v1",
          JSON.stringify({
            version: 1,
            owner: "mock-user",
            dataVersion: version,
            courseIds: ["mock-major"],
            goalCredits: 3,
            timeMode: "any",
            distribution: "any",
            preferredFreeDays: [],
            hardDays: false,
            targets: {
              assignment: { value: coverage === null ? null : 0.15, weight: 3 },
              ...(coverage === 50
                ? { teamwork: { value: 0.15, weight: 3 } }
                : {}),
            },
            general: {
              autoAdd: false,
              keywords: "",
              priorityCategory: "any",
              excludedCourseIds: [],
            },
          }),
        );
      },
      { version, coverage },
    );
    await page.route("**/api/**", async (route) => {
      const req = route.request(),
        path = new URL(req.url()).pathname;
      if (path === "/api/auth/me")
        return route.fulfill({
          json: {
            authenticated: true,
            csrf: "mock-csrf",
            user: { id: "mock-user", mode: "usaint" },
          },
        });
      if (path === "/api/journey/bootstrap")
        return route.fulfill({
          json: {
            mode: "usaint",
            ready: true,
            catalogConnected: true,
            dataVersion: version,
            analyzer: "sbert-hybrid",
            student: { maxCredits: 30 },
            catalog,
            graduationAreas: [],
            schoolCatalog: { live: true, planningOnly: true },
          },
        });
      assert.equal(path, "/api/journey/recommend");
      const sent = req.postDataJSON();
      assert.equal(sent.analyzer, "sbert-hybrid");
      assert.deepEqual(sent.courseIds, ["mock-major"]);
      assert.equal(
        sent.preferences.targets.assignment.weight,
        coverage === null ? 0 : 3,
      );
      if (coverage === 50)
        assert.equal(sent.preferences.targets.teamwork.weight, 3);
      return route.fulfill({
        json: {
          meta: {
            sample: false,
            academicConnected: true,
            dataVersion: version,
            status: "complete",
            requiredCredits: 3,
            featureSource: "review-sbert-hybrid",
            analysisId: "b".repeat(64),
            warning: "MOCK REVIEW ONLY",
            reviewAnalysis: {
              source: "authorized-provided",
              embeddingsConnected: true,
            },
          },
          plans: [
            {
              id: "mock-review-plan",
              kind: "balanced",
              title: "균형형",
              credits: 3,
              shortfallCredits: 0,
              addedCourseIds: [],
              generalReasons: [],
              graduationProgress: [],
              warnings: [],
              tradeoffs: [],
              sections: [
                {
                  id: "mock-section",
                  courseId: "mock-major",
                  courseName: "가상 전공",
                  professor: "가상 교수",
                  division: "01",
                  category: "전공선택",
                  credits: 3,
                  meetings: [{ day: 0, start: 540, end: 630 }],
                  matches,
                },
              ],
              metrics: {
                fit: coverage === 100 ? 95 : coverage === 50 ? 72 : 50,
                observedFit: coverage > 0 ? 95 : null,
                days: 1,
                freeDays: [1, 2, 3, 4],
                gapMinutes: 0,
                earliestStart: 540,
                latestEnd: 630,
                evidenceCoverage: coverage,
              },
            },
          ],
        },
      });
    });
    await page.goto(url + "/results.html");
    await page.locator('body[data-ready="true"]').waitFor();
    assert.equal(await page.locator(".event").count(), 1);
    assert.match(
      await page.locator(".result-summary").textContent(),
      /제공 강의평.*CPU SBERT/,
    );
    await page.locator("#reasons-button").click();
    const reason = await page.locator("#dialog-content").textContent();
    if (coverage > 0) {
      assert.match(reason, /내부 적합도 95점/);
      assert.match(
        reason,
        coverage === 50 ? /확인된 항목 1\/2/ : /확인된 항목 1\/1/,
      );
      if (coverage === 50) {
        assert.match(reason, /나머지 항목은 정보 부족/);
        assert.doesNotMatch(reason, /적합도 72점/);
      }
    } else {
      assert.doesNotMatch(reason, /적합도 50점/);
      assert.match(
        reason,
        coverage === 0 ? /시간·학점 조건을 기준으로 비교/ : /상관없음/,
      );
    }
    assert.deepEqual((await new AxeBuilder({ page }).analyze()).violations, []);
    await page.screenshot({
      path: `artifacts/review-reason-${coverage === null ? "any" : coverage}.png`,
      fullPage: true,
    });
    await page.locator("#close-dialog").click();
    await page.locator(".event").click();
    const detail = await page.locator("#dialog-content").textContent();
    if (coverage > 0) assert.match(detail, /적은 편/);
    else if (coverage === 0) assert.match(detail, /정보 부족/);
    assert.deepEqual(errors, []);
    states++;
    await context.close();
  }
  console.log(
    `School review UI passed ${states} fictional connected/evidence-missing/indifferent states. CPU analyzer request, exact selected subject, explanations and accessibility verified; no actual review accuracy claim.`,
  );
} finally {
  await browser.close();
}
