"""Public school lookup through synthetic responses only; never contacts school."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, AsyncMock, patch
from fastapi.testclient import TestClient
from backend.app.academic import LoginGate
from backend.app.main import app
from backend.app.course_lookup import CatalogUnavailable, credits_from_text, normalize_lectures, search_courses


def lecture(**kwargs):
    return NS(code="TEST001", name="가상 수업", division="01", professor="가상 교수", department="가상 학과",
              category="전공필수", time_points="3/3(0)", schedule_room="월 10:30~11:45 (가상 강의실)", target="가상 학과 2학년", **kwargs)


class CourseLookupTests(unittest.TestCase):
    def setUp(self):
        self.row = lecture()
        self.application = NS(find_lectures=AsyncMock(return_value=[self.row]))
        self.categories = NS(find_by_lecture=Mock(return_value="by-course"), find_by_professor=Mock(return_value="by-professor"))
        self.session_builder = NS(anonymous=Mock(return_value=object()), with_password=Mock(side_effect=AssertionError("No school authentication")))
        self.api = NS(USaintSessionBuilder=Mock(return_value=self.session_builder),
                      CourseScheduleApplicationBuilder=Mock(return_value=NS(build=AsyncMock(return_value=self.application))),
                      LectureCategoryBuilder=Mock(return_value=self.categories),
                      SemesterType=NS(ONE="one", TWO="two", SUMMER="summer", WINTER="winter"))
        self.setup = patch("backend.app.course_lookup.academic_status", return_value={"enabled":True, "provider":"python-rusaint"})
        self.loader = patch("backend.app.course_lookup.load_api", return_value=self.api)
        self.setup.start(); self.loader.start()

    def tearDown(self):
        self.loader.stop(); self.setup.stop()

    def test_course_lookup_is_anonymous_and_explicitly_not_recommendation_import(self):
        self.row.password = "PRIVATE_UPSTREAM_FIELD"
        self.row.syllabus = "PRIVATE_UPSTREAM_FIELD"
        result = search_courses(2026, "2", "course", "가상")
        self.session_builder.anonymous.assert_called_once()
        self.session_builder.with_password.assert_not_called()
        self.application.find_lectures.assert_awaited_once_with(2026, "two", "by-course")
        self.assertEqual(result["items"][0]["credits"], 3.0)
        self.assertEqual(result["items"][0]["eligibility"], "unknown")
        self.assertFalse(result["items"][0]["scheduleParsed"])
        self.assertFalse(result["meta"]["catalogConnected"])
        self.assertFalse(result["meta"]["sourceVerified"])
        self.assertNotIn("PRIVATE_UPSTREAM_FIELD", str(result))

    def test_professor_and_season_selection(self):
        search_courses(2027, "winter", "professor", "가상")
        self.categories.find_by_professor.assert_called_once_with("가상")
        self.application.find_lectures.assert_awaited_once_with(2027, "winter", "by-professor")

    def test_disabled_lookup_never_constructs_anonymous_session(self):
        with patch("backend.app.course_lookup.academic_status", return_value={"enabled":False}), self.assertRaises(CatalogUnavailable):
            search_courses(2026, "2", "course", "가상")
        self.api.USaintSessionBuilder.assert_not_called()

    def test_empty_results_are_not_fabricated_sample_results(self):
        self.application.find_lectures.return_value = []
        result = search_courses(2026, "2", "course", "없는")
        self.assertEqual(result["items"], [])
        self.assertEqual(result["meta"]["totalMatched"], 0)

    def test_result_limit_and_duplicates_are_explicit(self):
        rows = [deepcopy(self.row) for _ in range(201)]
        result = normalize_lectures(rows, 2026, "2")
        self.assertEqual(len(result["items"]), 200)
        self.assertTrue(result["meta"]["limited"])
        self.assertEqual(result["meta"]["totalMatched"], 201)
        self.assertTrue(all(row["duplicateIdentity"] for row in result["items"]))

    def test_unknown_credit_professor_and_schedule_are_preserved_not_invented(self):
        self.row.time_points = "미정"; self.row.professor = ""; self.row.schedule_room = None
        row = normalize_lectures([self.row], 2026, "2")["items"][0]
        self.assertIsNone(row["credits"])
        self.assertIsNone(row["scheduleText"])
        self.assertEqual(row["professor"], "")

    def test_credit_parser_accepts_only_documented_display_syntax(self):
        self.assertEqual(credits_from_text("3 / 3.0 (0)"), 3.0)
        self.assertEqual(credits_from_text("2/2"), 2.0)
        for value in ("3학점", "3", "-3/3", "3/99", "3/3?", ""):
            self.assertIsNone(credits_from_text(value))

    def test_malformed_native_fields_and_failures_are_redacted(self):
        for value in (None, "PRIVATE_BAD_FIELD"*100, "bad\ud800"):
            self.row.name = value
            with self.assertRaises(CatalogUnavailable) as caught:
                search_courses(2026, "2", "course", "가상")
            self.assertNotIn("PRIVATE_BAD_FIELD", str(caught.exception))
        self.application.find_lectures.side_effect = asyncio.TimeoutError("PRIVATE_BAD_FIELD")
        with self.assertRaises(CatalogUnavailable) as caught:
            search_courses(2026, "2", "course", "가상")
        self.assertNotIn("PRIVATE_BAD_FIELD", str(caught.exception))

    def test_invalid_query_never_contacts_school(self):
        for values in ((True,"2","course","가상"), (2026,"bad","course","가상"), (2026,"2","wrong","가상"), (2026,"2","course","  ")):
            with self.assertRaises(ValueError): search_courses(*values)
        self.api.USaintSessionBuilder.assert_not_called()

    def test_api_validation_no_credentials_and_error_headers(self):
        with TestClient(app) as client, patch("backend.app.main.lookup_gate", LoginGate(limit=100)):
            valid = {"year":2026,"semester":"2","searchBy":"course","query":"가상"}
            for changes in ({"year":True}, {"year":"2026"}, {"query":"  "}, {"query":"x"}, {"password":"PRIVATE_BAD_FIELD"}):
                response = client.post("/api/catalog/search", json={**valid, **changes})
                self.assertEqual(response.status_code, 422)
                self.assertNotIn("PRIVATE_BAD_FIELD", response.text)
            response = client.post("/api/catalog/search", json=valid)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("set-cookie", response.headers)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(client.post("/api/catalog/search", json=valid, headers={"Origin":"https://evil.example"}).status_code, 403)
            self.application.find_lectures.side_effect = ValueError("PRIVATE_BAD_FIELD")
            response = client.post("/api/catalog/search", json=valid)
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("PRIVATE_BAD_FIELD", response.text)

    def test_api_rate_limit_is_explicit(self):
        with TestClient(app) as client, patch("backend.app.main.lookup_gate", LoginGate(limit=1)):
            request = {"year":2026,"semester":"2","query":"가상"}
            self.assertEqual(client.post("/api/catalog/search", json=request).status_code, 200)
            response = client.post("/api/catalog/search", json=request)
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response.headers["Retry-After"], "60")
