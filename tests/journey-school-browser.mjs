// All APIs are explicitly fabricated fixtures. No school request, credential, DB write or accuracy claim.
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
try {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1040 },
    reducedMotion: "reduce",
    acceptDownloads: true,
  });
  const page = await context.newPage(),
    errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const version = "a".repeat(64);
  const sections = [
    {
      id: "mock-major-1",
      courseId: "mock-major",
      courseName: "가짜 학교 응답 전공",
      category: "전공선택",
      credits: 3,
      professor: "가상 교수 A",
      division: "01",
      meetings: [{ day: 0, start: 540, end: 630 }],
      fit: 90,
      matches: [],
    },
    {
      id: "mock-general-1",
      courseId: "mock-general",
      courseName: "가짜 학교 응답 교양",
      category: "교양선택",
      credits: 2,
      professor: "가상 교수 B",
      division: "01",
      meetings: [{ day: 2, start: 720, end: 810 }],
      fit: 50,
      matches: [],
    },
  ];
  const plan = {
    id: sections
      .map((s) => s.id)
      .sort()
      .join("|"),
    kind: "balanced",
    title: "균형형",
    credits: 5,
    shortfallCredits: 0,
    sections,
    addedCourseIds: ["mock-general"],
    generalReasons: [
      {
        courseId: "mock-general",
        courseName: "가짜 학교 응답 교양",
        keywordMatch: 0,
        categoryPrioritized: false,
      },
    ],
    graduationProgress: [
      { name: "가짜 검수 영역", remainingCredits: 2, coveredCredits: 2 },
    ],
    graduationAreaProgress: {
      requiredCount: 3,
      completedCount: 1,
      newAreas: ["가상 새 영역"],
      remainingCount: 1,
      sourceVerified: false,
    },
    warnings: [],
    tradeoffs: [],
    metrics: {
      fit: 70,
      days: 2,
      dayList: [0, 2],
      freeDays: [1, 3, 4],
      gapMinutes: 0,
      latestEnd: 810,
      earliestStart: 540,
      missingEvidence: [],
    },
  };
  let sent,
    requests = 0;
  const meta = {
    sample: false,
    academicConnected: true,
    catalogConnected: true,
    dataVersion: version,
    sourceVerified: false,
    status: "complete",
    requiredCredits: 3,
    analysisId: "b".repeat(64),
    policyVersion: "c".repeat(64),
    featureSource: "review-sbert-hybrid",
    embeddingsConnected: true,
    warning:
      "가짜 응답 검사 · 학교 최종 수강 허가·자리 확보·졸업 확정을 보장하지 않습니다.",
  };
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/auth/me")
      return route.fulfill({
        json: {
          authenticated: true,
          user: { id: "mock-school-user", mode: "usaint", recoverable: true },
          csrf: "FAKE_TEST_ONLY",
          academicSetup: { enabled: false },
        },
      });
    if (path === "/api/journey/bootstrap")
      return route.fulfill({
        json: {
          mode: "usaint",
          ready: true,
          catalogConnected: true,
          sourceVerified: false,
          student: {
            name: "가짜 학생",
            department: "가짜 학과",
            grade: 2,
            maxCredits: 18,
          },
          dataVersion: version,
          analyzer: "sbert-hybrid",
          graduationAreas: [
            {
              name: "가짜 검수 영역",
              remainingCredits: 2,
              courseIds: ["mock-general"],
            },
          ],
          catalog: sections.map((s) => ({
            id: s.courseId,
            name: s.courseName,
            credits: s.credits,
            category: s.category,
            eligible: true,
            sectionCount: 1,
            description: "가짜 응답",
          })),
        },
      });
    if (path === "/api/journey/recommend") {
      requests++;
      sent = route.request().postDataJSON();
      return route.fulfill({ json: { plans: [plan], meta } });
    }
    throw new Error("Unexpected API in mocked school UI: " + path);
  });
  let states = 0;
  const ready = () =>
    page.waitForFunction(() => document.body.dataset.ready === "true");
  const inspect = async () => {
    const report = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze();
    assert.deepEqual(
      report.violations.map((v) => v.id),
      [],
    );
    states++;
  };
  await page.goto(url + "/courses.html");
  await ready();
  assert.equal(await page.locator(".mode-chip").textContent(), "학교 로그인");
  assert.match(await page.locator(".page-intro").textContent(), /과목|시간표/);
  await page.locator("#course-search").fill("전공");
  await page.locator('[data-course="mock-major"]').click();
  await inspect();
  await page.locator("#courses-next").click();
  await page.waitForURL("**/basics.html");
  await ready();
  await page.locator("#goal-credits").fill("5");
  await page.getByRole("button", { name: "수업 취향 고르기" }).click();
  await page.waitForURL("**/needs.html");
  await ready();
  await inspect();
  await page.locator('[name="assignment"][value="0.15"]').check();
  await page.getByRole("button", { name: "교양 설정하기" }).click();
  await page.waitForURL("**/general.html");
  await ready();
  await inspect();
  await page.locator("#recommend-button").click();
  await page.waitForURL("**/results.html");
  await ready();
  assert.deepEqual(sent.courseIds, ["mock-major"]);
  assert.equal(sent.goalCredits, 5);
  assert.equal(sent.analyzer, "sbert-hybrid");
  assert.equal(await page.locator(".event").count(), 2);
  assert.match(
    await page.locator(".result-summary").textContent(),
    /CPU SBERT 혼합 분석/,
  );
  assert(
    !(await page
      .locator(".result-summary")
      .textContent()
      .then((t) => t.includes("예제 강의평"))),
  );
  await inspect();
  await page.locator("#reasons-button").click();
  assert.match(
    await page.locator("#dialog-content").textContent(),
    /부족 2학점 중 이번 조합 2학점/,
  );
  assert.match(
    await page.locator("#dialog-content").textContent(),
    /기존 1개 \+ 이번 새 영역 1개/,
  );
  await inspect();
  await page.locator("#close-dialog").click();
  await page.locator("#save-timetable").click();
  assert.match(
    await page.locator("#dialog-content").textContent(),
    /같은 학교 계정/,
  );
  await inspect();
  await page.locator("#close-dialog").click();
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.locator("#export-png").click(),
  ]);
  assert.match(download.suggestedFilename(), /검수자료.png$/);
  meta.sample = true;
  await page.reload();
  await ready();
  assert.equal(await page.locator(".event").count(), 0);
  assert.match(await page.locator("#page-error").textContent(), /추천 응답/);
  await inspect();
  assert.equal(requests, 2);
  assert.deepEqual(errors, []);
  console.log(
    `Mock prepared-school journey passed ${states} accessibility states: ready catalog flow, configured analyzer, graduation explanation, recoverable account notice, PNG label and sample-mix rejection. All API responses fabricated; no school requests/DB writes.`,
  );
} finally {
  await browser.close();
}
