"""Desktop flow adapter on synthetic catalog only; no school login or external data."""
from copy import deepcopy
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.app.main import app, database
from backend.app.academic import LoginGate
from backend.app.engine import RecommendationError, overlap
from backend.app.journey import keyword_scores, recommend_journey
from backend.app.sample_data import CATALOG


def payload(**changes):
    return {"courseIds":["data-structures","architecture","web-programming"], "preferences":{}, "pins":{},
            "goalCredits":15, "distribution":"any", "general":{"autoAdd":True,"keywords":"", "priorityCategory":"any", "excludedCourseIds":[]}, **changes}


class JourneyEngineTests(unittest.TestCase):
    def test_auto_general_fills_without_removing_selected_courses(self):
        result = recommend_journey(payload(goalCredits=12), CATALOG, 19)
        self.assertTrue(result["plans"])
        self.assertTrue(result["meta"]["goalMatched"])
        for plan in result["plans"]:
            self.assertEqual(plan["credits"], 12)
            self.assertEqual(set(plan["addedCourseIds"]), {"humanities"})
            self.assertNotIn('writing', [s['courseId'] for s in plan['sections']])
            ids = [s["courseId"] for s in plan["sections"]]
            self.assertEqual(len(ids),len(set(ids)))
            self.assertTrue(set(payload()["courseIds"]).issubset(ids))
            meetings = [m for s in plan["sections"] for m in s["meetings"]]
            self.assertFalse(any(overlap(a,b) for i,a in enumerate(meetings) for b in meetings[i+1:]))

    def test_auto_off_and_exclusion_are_not_silently_ignored(self):
        general = payload()["general"]
        for changes,expected in [({"autoAdd":False},9),({"excludedCourseIds":["humanities"]},9)]:
            result = recommend_journey(payload(general={**general,**changes}),CATALOG,19)
            self.assertTrue(result["plans"])
            self.assertTrue(all(p["credits"] == expected for p in result["plans"]))
            self.assertFalse(result["meta"]["goalMatched"])

    def test_non_attainable_goal_reports_shortfall_and_never_exceeds(self):
        result = recommend_journey(payload(goalCredits=14),CATALOG,19)
        self.assertTrue(all(p["credits"] == 12 and p["shortfallCredits"] == 2 for p in result["plans"]))

    def test_directly_selected_general_is_not_duplicated(self):
        result = recommend_journey(payload(courseIds=["data-structures","writing"],goalCredits=9),CATALOG,19)
        self.assertTrue(all(p["addedCourseIds"] == ["humanities"] for p in result["plans"]))

    def test_tfidf_is_deterministic_and_unknown_keyword_not_fabricated(self):
        scores = keyword_scores([{"id":"one","name":"글쓰기 수업","category":"교양","description":""},
                                 {"id":"two","name":"경제 수업","category":"교양","description":""}],"글쓰기")
        self.assertGreater(scores["one"],0)
        self.assertEqual(scores["two"],0)
        self.assertEqual(keyword_scores(CATALOG,"없는키워드"), {c["id"]:0 for c in CATALOG})
        self.assertEqual(keyword_scores([],"글쓰기"), {})

    def test_korean_keyword_matches_literal_unspaced_metadata_not_invented_semantics(self):
        courses=[{'id':'psych','name':'생활속심리학','category':'교양','description':''},
            {'id':'film','name':'영화로보는사회','category':'교양','description':''},
            {'id':'other','name':'문학과예술','category':'교양','description':''}]
        before=deepcopy(courses)
        for word,cid in (('심리','psych'),('영화','film')):
            scores=keyword_scores(courses,word)
            self.assertGreater(scores[cid],0)
            self.assertEqual(scores['other'],0)
        self.assertEqual(keyword_scores(courses,'없는분야'),{c['id']:0 for c in courses})
        self.assertEqual(courses,before)

    def test_impossible_general_credits_and_hard_days_do_not_use_the_candidate_pool(self):
        base=next(c for c in CATALOG if c['id']=='writing')
        base=deepcopy(base);base['category']='교양선택'  # This case tests elective feasibility, not a required filler.
        extras=[]
        for i in range(24):
            c=deepcopy(base);c['id']=f'impossible-{i}';c['name']='심리학';c['credits']=6 if i<12 else 3
            for j,s in enumerate(c['sections']):
                s['id']=f'impossible-{i}-{j}'
                if i>=12:
                    for m in s['meetings']:m['day']=4
            extras.append(c)
        catalog=[deepcopy(next(c for c in CATALOG if c['id']=='data-structures')),deepcopy(base),*extras]
        result=recommend_journey(payload(courseIds=['data-structures'],goalCredits=6,
            preferences={'hardFreeDays':[4]},general={**payload()['general'],'keywords':'심리'}),catalog,19)
        self.assertTrue(result['meta']['goalMatched']);self.assertFalse(result['meta']['candidatePoolLimited'])
        self.assertEqual(result['meta']['generalCandidateCount'],1)
        self.assertTrue(all(p['addedCourseIds']==['writing'] for p in result['plans']))

    def test_hard_days_and_pins_preserved(self):
        result = recommend_journey(payload(pins={"data-structures":"ds-B"},preferences={"hardFreeDays":[4]}),CATALOG,19)
        self.assertTrue(result["plans"])
        for plan in result["plans"]:
            self.assertIn("ds-B",[s["id"] for s in plan["sections"]])
            self.assertFalse(any(m["day"] == 4 for s in plan["sections"] for m in s["meetings"]))

    def test_bad_goals_exclusions_and_selected_ineligible_rejected(self):
        for request in [payload(goalCredits=8),payload(goalCredits=20),payload(courseIds=["linear-algebra"]),
                        payload(general={**payload()["general"],"excludedCourseIds":["data-structures"]}),
                        payload(courseIds=["writing"],general={**payload()["general"],"excludedCourseIds":["writing"]})]:
            with self.subTest(request=request),self.assertRaises(RecommendationError):
                recommend_journey(request,CATALOG,19)

    def test_limited_not_infeasible_and_input_not_mutated(self):
        request=payload(); before=deepcopy(request); catalog=deepcopy(CATALOG)
        result = recommend_journey(request,catalog,19,max_nodes=1)
        self.assertEqual(result["meta"]["status"],"limited")
        self.assertEqual(request,before); self.assertEqual(catalog,CATALOG)
        result = recommend_journey(payload(preferences={"hardFreeDays":[0,1,2,3,4]}),CATALOG,19)
        self.assertEqual(result["meta"]["status"],"infeasible")

    def test_distinct_plans_titles_and_subset_size(self):
        result=recommend_journey(payload(preferences={"targets":{"assignment":{"value":.15,"weight":3}}}),CATALOG,19)
        self.assertLessEqual(len(result["plans"]),3)
        self.assertEqual(len({p["id"] for p in result["plans"]}),len(result["plans"]))
        self.assertEqual([p["kind"] for p in result["plans"]][0],"balanced")


class JourneyApiTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.env=patch.dict(os.environ,{"SSU_DATABASE_PATH":str(Path(self.temp.name)/"journey.sqlite3"),"SSU_ENABLE_USAINT":"0"})
        self.env.start(); database.cache_clear(); self.client=TestClient(app)
        self.gate=patch("backend.app.main.journey_gate",LoginGate(limit=100));self.gate.start()

    def tearDown(self):
        self.client.close(); database.cache_clear(); self.gate.stop(); self.env.stop(); self.temp.cleanup()

    def test_recommendation_rate_limit_is_explicit(self):
        self.client.post("/api/auth/demo",json={})
        with patch("backend.app.main.journey_gate",LoginGate(limit=1)):
            self.assertEqual(self.client.post("/api/journey/recommend",json=payload()).status_code,200)
            response=self.client.post("/api/journey/recommend",json=payload())
            self.assertEqual(response.status_code,429)
            self.assertEqual(response.headers["Retry-After"],"60")

    def test_new_default_pages_no_internal_tools_and_login_required(self):
        self.assertEqual(self.client.get("/api/journey/bootstrap").status_code,401)
        self.assertEqual(self.client.post("/api/journey/recommend",json=payload()).status_code,401)
        for name in ("index","login","courses","basics","needs","general","results"):
            response=self.client.get("/" if name == "index" else f"/{name}.html")
            self.assertEqual(response.status_code,200)
            self.assertIn("/journey.js",response.text)
        for old in ("/reviews.html","/system.html","/mapping.html","/academic.html"):
            self.assertEqual(self.client.get(old).status_code,404)

    def test_sample_bootstrap_and_computed_result(self):
        self.client.post("/api/auth/demo",json={})
        response=self.client.get("/api/journey/bootstrap")
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()["mode"],"sample")
        self.assertNotIn("completedCourses",response.json()["student"])
        response=self.client.post("/api/journey/recommend",json=payload())
        self.assertEqual(response.status_code,200)
        self.assertTrue(response.json()["meta"]["sample"])
        self.assertFalse(response.json()["meta"]["academicConnected"])
        self.assertEqual(response.json()["meta"]["featureSource"],"review-rules")

    def test_mascot_release_assets_have_fresh_urls_and_original_image(self):
        version = "school-record-20261203"
        for name in ("index", "login", "courses", "basics", "needs", "general", "results"):
            response = self.client.get("/" if name == "index" else f"/{name}.html")
            self.assertIn('/journey.js?v=elective-evidence-20261203', response.text)
            self.assertIn(f'/journey.css?v={version}', response.text)
        style = self.client.get(f"/journey.css?v={version}")
        self.assertIn(f'/base.css?v={version}', style.text)
        script = self.client.get("/journey.js?v=elective-evidence-20261203")
        self.assertIn("/school-mascot.png", script.text)
        self.assertNotIn("/mascot.svg", script.text)
        image = self.client.get("/school-mascot.png")
        self.assertEqual(image.status_code, 200)
        self.assertEqual(image.headers["content-type"], "image/png")
        self.assertTrue(image.content.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_school_session_no_fake_catalog_or_recommendation(self):
        with patch("backend.app.main.fetch_academic",return_value={"mode":"usaint","name":"가짜 학교 응답","department":"가상 학과","maxCredits":None}):
            login=self.client.post("/api/auth/usaint",json={"studentId":"20260001","password":"FAKE_TEST_ONLY"})
        self.assertEqual(login.json()["userId"], self.client.get("/api/auth/me").json()["user"]["id"])
        self.assertNotIn("20260001", login.text)
        response=self.client.get("/api/journey/bootstrap")
        self.assertEqual(response.json()["catalog"],[])
        self.assertIsNone(response.json()["student"]["maxCredits"])
        self.assertEqual(self.client.post("/api/journey/recommend",json=payload()).status_code,409)

    def test_strict_schema_origin_and_redacted_errors(self):
        self.client.post("/api/auth/demo",json={})
        for changes in ({"goalCredits":True},{"goalCredits":"15"},{"password":"PRIVATE_TEST_INPUT"},
                        {"general":{"autoAdd":"true"}}, {"preferences":{"arbitrary":"PRIVATE_TEST_INPUT"}}):
            response=self.client.post("/api/journey/recommend",json={**payload(),**changes})
            self.assertEqual(response.status_code,422)
            self.assertNotIn("PRIVATE_TEST_INPUT",response.text)
        self.assertEqual(self.client.post("/api/journey/recommend",json=payload(),headers={"Origin":"https://evil.example"}).status_code,403)
