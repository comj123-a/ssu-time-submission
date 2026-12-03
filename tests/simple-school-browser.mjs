// All school responses here are fictional. Never opens a real user's browser/session.
import assert from "node:assert/strict";
import { chromium } from "playwright";
import AxeBuilder from "@axe-core/playwright";
const browser = await chromium.launch({
  headless: true,
  channel: process.env.BROWSER_CHANNEL || "msedge",
});
const url = process.env.TEST_URL || "http://127.0.0.1:8767";
try {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1040 },
    reducedMotion: "reduce",
  });
  const page = await context.newPage(),
    errors = [];
  const fieldLookup = Promise.withResolvers();
  let fieldLookupReleased = false;
  page.on("pageerror", (e) => errors.push(e.message));
  let prepared = false,
    authenticated = false,
    owner = "mock-user",
    general = false,
    majorCalls = 0,
    generalCalls = 0,
    failGeneral = false,
    limitValue = null,
    failLimit = false,
    states = 0,
    sent;
  const catalog = () =>
    prepared
      ? [
          {
            id: "mock-major",
            name: "가상 전공",
            category: "전공선택",
            credits: 3,
            eligible: true,
            sectionCount: 2,
          },
          {
            id: "mock-recorded",
            name: "가상 성적기록 과목",
            category: "전공선택",
            credits: 3,
            eligible: true,
            hasGradeRecord: true,
            sectionCount: 1,
          },
          {
            id: "mock-blocked",
            name: "가상 학년제한 과목",
            category: "전공선택",
            credits: 3,
            eligible: false,
            sectionCount: 1,
          },
          ...(general
            ? [
                {
                  id: "mock-general",
                  name: "가상 교양",
                  category: "교양선택",
                  credits: 2,
                  eligible: true,
                  sectionCount: 1,
                },
              ]
            : []),
        ]
      : [];
  const version = () => (general ? "b".repeat(64) : "a".repeat(64));
  await page.route("**/api/**", async (route) => {
    const req = route.request(),
      path = new URL(req.url()).pathname;
    const reply = (json) => route.fulfill({ json });
    if (path === "/api/auth/me")
      return reply({
        authenticated,
        academicSetup: { enabled: true },
        csrf: "mock-csrf",
        user: authenticated ? { id: owner, mode: "usaint", recoverable: true } : undefined,
      });
    if (path === "/api/auth/usaint") {
      assert.deepEqual(req.postDataJSON(), {
        studentId: "90000000",
        password: "LOCAL_TEST_PASSWORD",
      });
      authenticated = true;
      return reply({ ok: true, mode: "usaint", academicConnected: true, userId: owner });
    }
    if (path === "/api/journey/bootstrap")
      return reply({
        mode: "usaint",
        ready: prepared,
        catalogConnected: prepared,
        dataVersion: version(),
        analyzer: "rules",
        student: {
          name: "가상 학생",
          maxCredits: limitValue ?? 30,
          department: "가상 학과",
          grade: 2,
        },
        schoolRecord: {
          earnedCredits: 74,
          schoolCreditLimit: null,
          completedCourseNames: ["이수한 가상 과목"],
        },
        academicPlanning: {
          limit: {
            kind: limitValue === null ? "unknown" : "user-confirmed-school",
            userLimit: limitValue,
          },
          totalRemainingCredits: 30,
          creditRequirements: [
            { name: "교양필수", remainingCredits: 2 },
            { name: "교양선택", remainingCredits: 3 },
          ],
          graduationFinalVerified: false,
        },
        catalog: catalog(),
        schoolCatalog: {
          enabled: true,
          live: prepared,
          planningOnly: prepared,
        },
        graduationAreas: [],
      });
    if (path === "/api/journey/plans") return reply({ items: [] });
    if (path === "/api/journey/preferences") return reply({ value: null });
    assert.equal(req.headers()["x-ssu-csrf"], "mock-csrf");
    if (path === "/api/auth/logout") {
      authenticated = false;
      return reply({ ok: true });
    }
    if (path === "/api/journey/academic-limit") {
      const body = req.postDataJSON();
      assert.equal(body.confirmed, body.maxCredits !== null);
      if (failLimit)
        return route.fulfill({
          status: 503,
          json: { detail: { message: "한도 저장 실패" } },
        });
      limitValue = body.maxCredits;
      return reply({
        ok: true,
        limit: { cap: limitValue ?? 30 },
        eligibilityVerifiedBySchool: false,
      });
    }
    if (path === "/api/journey/prepare-major") {
      majorCalls++;
      prepared = true;
      return reply({ ok: true, dataVersion: version() });
    }
    if (path === "/api/journey/elective-options") {
      await fieldLookup.promise;
      return reply({ fields: ["가상 교양 분야"] });
    }
    if (path === "/api/journey/prepare-general") {
      assert.equal(fieldLookupReleased, true);
      generalCalls++;
      assert.equal(req.postDataJSON().keywords, "심리");
      assert.deepEqual(req.postDataJSON().courseIds, ["mock-major"]);
      assert.equal(req.postDataJSON().goalCredits, 5);
      if (failGeneral)
        return route.fulfill({
          status: 503,
          json: { detail: { message: "교양 조회 실패" } },
        });
      general = true;
      return reply({ ok: true, dataVersion: version() });
    }
    if (path === "/api/journey/recommend") {
      sent = req.postDataJSON();
      const fillElective = sent.goalCredits > 3;
      const missingAssignment = {
        feature: "assignment", label: "과제량", wanted: 0.15, actual: null, support: 0,
      };
      return reply({
        meta: {
          sample: false,
          academicConnected: true,
          dataVersion: version(),
          status: "complete",
          requiredCredits: 3,
          featureSource: "missing",
          planningOnly: true,
          studentConfirmed: false,
          creditLimitConfirmed: false,
          warning: "학교 수강 조건 확인 필요",
        },
        plans: [
          {
            id: "mock-plan",
            kind: "balanced",
            title: "가상 균형안",
            credits: fillElective ? 5 : 3,
            sections: [
              {
                id: "mock-major-1",
                courseId: "mock-major",
                courseName: "가상 전공",
                professor: "자동 비교된 가상 교수",
                division: "01",
                credits: 3,
                category: "전공선택",
                meetings: [{ day: 0, start: 540, end: 615 }],
                matches: [missingAssignment],
              },
              ...(fillElective
                ? [
                    {
                      id: "mock-general-1",
                      courseId: "mock-general",
                      courseName: "가상 교양",
                      professor: "가상 교양 교수",
                      division: "01",
                      credits: 2,
                      category: "교양선택",
                      generalFields: ["가상 교양 분야"],
                      evidenceCount: 0,
                      meetings: [{ day: 2, start: 780, end: 855 }],
                      matches: [missingAssignment],
                    },
                  ]
                : []),
            ],
            addedCourseIds: fillElective ? ["mock-general"] : [],
            generalReasons: [],
            graduationProgress: [],
            warnings: [],
            tradeoffs: [],
            metrics: {
              days: fillElective ? 2 : 1,
              freeDays: fillElective ? [1, 3, 4] : [1, 2, 3, 4],
              gapMinutes: 0,
              earliestStart: 540,
              latestEnd: fillElective ? 855 : 615,
              fit: 50,
              observedFit: null,
              evidenceCoverage: 0,
            },
          },
        ],
      });
    }
    throw new Error("Unexpected API in simple school test: " + path);
  });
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
    assert(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    );
    states++;
  };
  await page.goto(url + "/login.html");
  await ready();
  await page.locator("#student-id").fill("90000000");
  await page.locator("#school-password").fill("LOCAL_TEST_PASSWORD");
  page.once("dialog", (dialog) => dialog.accept());
  await page.locator("#school-submit").click();
  await page.waitForURL("**/courses.html");
  await ready();
  assert.equal(majorCalls, 1);
  assert.equal(generalCalls, 0);
  const record = page.getByRole("region", { name: "유세인트 로그인 완료" });
  assert.match(await record.textContent(), /가상 학생 · 학번 90000000/);
  assert.match(await record.textContent(), /가상 학과 · 2학년/);
  assert.match(await record.textContent(), /누적 취득 74학점/);
  assert.doesNotMatch(await record.textContent(), /학교 조회 수강 한도/);
  await record.getByText("이수 과목 1개 보기").click();
  await record.getByRole("button", { name: "저장한 시간표·조건" }).click();
  const dialog = page.getByRole("dialog", { name: "저장한 시간표·조건" });
  await dialog.getByText("저장한 시간표가 없어요.").waitFor();
  await dialog.getByRole("button", { name: "창 닫기" }).click();
  assert.equal(await record.getByText("이수한 가상 과목").isVisible(), true);
  await record.getByText("이수 과목 1개 보기").click();
  assert.equal(await page.locator("[data-course]").count(), 0);
  for (const selector of [
    "#school-options-form",
    "#school-load-form",
    "#school-confirm-form",
    "[data-school-detail]",
  ])
    assert.equal(await page.locator(selector).count(), 0);
  assert.equal(await page.locator("#detail-dialog").isVisible(), false);
  await inspect();
  await page.locator("#course-search").fill("과목");
  await page.locator('[data-course="mock-recorded"]').waitFor();
  assert.equal(await page.locator('[data-course="mock-recorded"]').count(), 1);
  assert.equal(await page.locator('[data-course="mock-blocked"]').count(), 0);
  await page.locator("#course-search").fill("전공");
  await page.locator('[data-course="mock-major"]').waitFor();
  await page.locator("#course-search").press("Enter");
  assert.match(await page.locator("#cart").textContent(), /가상 전공/);
  assert.equal(await page.locator("#detail-dialog").isVisible(), false);
  await inspect();
  await page.locator("#courses-next").click();
  await page.waitForURL("**/basics.html");
  await ready();
  assert.equal(await page.locator("#school-confirm-form").count(), 0);
  await page.locator("#goal-credits").fill("5");
  assert.equal(await page.locator("#academic-limit").inputValue(), "");
  await page.locator("#academic-limit").fill("4");
  failLimit = true;
  await page.getByRole("button", { name: "수업 취향 고르기" }).click();
  await page.waitForFunction(() =>
    document.getElementById("page-error").textContent.includes("실패"),
  );
  assert.equal(new URL(page.url()).pathname, "/basics.html");
  assert.equal(await page.locator("#goal-credits").inputValue(), "5");
  assert.equal(limitValue, null);
  await inspect();
  failLimit = false;
  await page.getByRole("button", { name: "수업 취향 고르기" }).click();
  await page.waitForFunction(() =>
    document.getElementById("page-error").textContent.includes("한도를 넘"),
  );
  assert.equal(limitValue, 4);
  assert.equal(await page.locator("#goal-credits").inputValue(), "5");
  await page.screenshot({
    path: "artifacts/academic-limit-basics.png",
    fullPage: true,
  });
  await inspect();
  await page.locator("#academic-limit").fill("6");
  await page.getByRole("button", { name: "수업 취향 고르기" }).click();
  await page.waitForURL("**/needs.html");
  await ready();
  await page.locator('label:has([name="assignment"][value="0.15"])').click();
  await page.locator('[data-priority="assignment"]').click();
  await page
    .locator('label:has([name="recommend-priority"][value="taste"])')
    .click();
  await inspect();
  await page.getByRole("button", { name: "교양 설정하기" }).click();
  await page.waitForURL("**/general.html");
  await ready();
  assert.match(await page.locator("main").textContent(), /교양필수 2/);
  assert.match(await page.locator("main").textContent(), /영역·채플/);
  await page.screenshot({
    path: "artifacts/academic-general.png",
    fullPage: true,
  });
  assert.equal(generalCalls, 0);
  await page.locator("#general-keywords").fill("심리");
  await inspect();
  assert.equal(await page.locator("#recommend-button").isDisabled(), true);
  assert.match(
    await page.locator("#recommend-button").textContent(),
    /교양 분야 불러오는 중/,
  );
  assert.equal(generalCalls, 0);
  fieldLookupReleased = true;
  fieldLookup.resolve();
  await page.getByRole("button", { name: "시간표 추천받기" }).click();
  await page.waitForURL("**/results.html");
  await ready();
  assert.equal(generalCalls, 1);
  assert.deepEqual(sent.courseIds, ["mock-major"]);
  assert.equal(sent.goalCredits, 5);
  assert.equal(sent.preferences.targets.assignment.weight, 3);
  assert.equal(sent.preferences.priority, "taste");
  assert.equal(sent.general.autoAdd, true);
  assert.equal(await page.locator(".event").count(), 2);
  assert.match(
    await page.locator(".result-summary").textContent(),
    /강의평 미연결/,
  );
  await inspect();
  await page.getByRole("button", { name: "이 안의 강의평 근거" }).click();
  const automatic = page.getByRole("region", { name: "자동 추가 교양의 추천 이유" });
  assert.match(await automatic.textContent(), /가상 교양 2학점/);
  assert.match(await automatic.textContent(), /개설 분야 · 가상 교양 분야/);
  assert.doesNotMatch(await automatic.textContent(), /강의평이 없어요|성향 미확정/);
  await page.locator("#close-dialog").click();
  await page.locator("#reasons-button").click();
  assert.match(
    await page.locator("#dialog-content").textContent(),
    /시간·학점 조건을 기준으로 비교/,
  );
  const draft = await page.evaluate(() =>
    JSON.parse(sessionStorage.getItem("ssutime-desktop-draft-v1")),
  );
  assert.equal(draft.dataVersion, version());
  assert.deepEqual(draft.courseIds, ["mock-major"]);
  await page.goto(url + "/general.html");
  await ready();
  failGeneral = true;
  await page.locator("#recommend-button").click();
  await page.waitForFunction(
    () => !document.getElementById("recommend-button").disabled,
  );
  assert.match(await page.locator("#page-error").textContent(), /실패|요청/);
  assert.equal(new URL(page.url()).pathname, "/general.html");
  assert.equal(await page.locator("#general-keywords").inputValue(), "심리");
  assert.deepEqual(
    await page.evaluate(
      () =>
        JSON.parse(sessionStorage.getItem("ssutime-desktop-draft-v1"))
          .courseIds,
    ),
    ["mock-major"],
  );
  await inspect();
  const beforeSkip = generalCalls;
  failGeneral = false;
  await page.goto(url + "/basics.html");
  await ready();
  await page.locator("#goal-credits").fill("3");
  await page.getByRole("button", { name: "수업 취향 고르기" }).click();
  await page.waitForURL("**/needs.html");
  await ready();
  await page.getByRole("button", { name: "교양 설정하기" }).click();
  await page.waitForURL("**/general.html");
  await ready();
  assert.equal(
    await page.locator("#elective-credits strong").textContent(),
    "남은 0학점",
  );
  await page.locator("#recommend-button").click();
  await page.waitForURL("**/results.html");
  await ready();
  assert.equal(generalCalls, beforeSkip);
  assert.equal(sent.goalCredits, 3);
  assert.deepEqual(sent.courseIds, ["mock-major"]);
  owner = "other-mock-user";
  await page.goto(url + "/courses.html");
  await ready();
  assert.doesNotMatch(await record.textContent(), /90000000/);
  owner = "mock-user";
  await page.reload();
  await ready();
  assert.match(await record.textContent(), /학번 90000000/);
  await page.getByRole("button", { name: "세션 종료" }).click();
  await page.getByRole("button", { name: "로그아웃" }).click();
  await page.waitForURL("**/login.html");
  await ready();
  assert.equal(
    await page.evaluate(() => sessionStorage.getItem("ssutime-tab-school-student")),
    null,
  );
  assert.deepEqual(errors, []);
  console.log(
    `Simple school journey passed ${states} accessible states: backend major preparation, search-only subject selection, no category/section/confirmation UI, direct needs step, later general preparation and preserved subject selection. All campus responses fictional.`,
  );
} finally {
  await browser.close();
}
