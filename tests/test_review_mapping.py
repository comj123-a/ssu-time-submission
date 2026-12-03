"""Mapping preparation uses synthetic metadata; no school access or DB mutation."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.app.academic import LoginGate
from backend.app.main import app
from backend.app.review_mapping import MappingInvalid, MappingRequest, example_input, prepare_mapping


class ReviewMappingTests(unittest.TestCase):
    def setUp(self):
        self.body = example_input()

    def run_mapping(self, **changes):
        return prepare_mapping(MappingRequest.model_validate({**self.body, **changes}))

    def test_six_statuses_and_no_verified_or_applied_claim(self):
        result = self.run_mapping()
        self.assertEqual(set(result["meta"]["counts"]), {"matched", "ambiguous", "historical-term", "needs-term", "identifier-conflict", "unmatched"})
        self.assertEqual(result["meta"]["referenceCount"], 6)
        for flag in ("sourceVerified", "persisted", "recommendationApplied"):
            self.assertFalse(result["meta"][flag])
        matched = result["items"][0]
        self.assertEqual(matched["selectedSectionId"], "fake-course-002-A")
        self.assertIn("outside-current-grid", matched["candidates"][0]["blockers"])
        self.assertFalse(matched["sourceVerified"])
        ambiguous = result["items"][1]
        self.assertIsNone(ambiguous["selectedSectionId"])
        self.assertEqual(len(ambiguous["candidates"]), 2)
        self.assertEqual(ambiguous["candidates"][1]["eligibility"], "unknown")

    def test_manual_resolution_keeps_all_candidates_and_separate_basis(self):
        result = self.run_mapping(resolutions={"example-ambiguous":"fake-course-001-B"})
        row = result["items"][1]
        self.assertEqual(row["status"], "matched")
        self.assertEqual(row["initialStatus"], "ambiguous")
        self.assertEqual(row["basis"], "manual-choice")
        self.assertEqual(row["selectedSectionId"], "fake-course-001-B")
        self.assertEqual(len(row["candidates"]), 2)
        self.assertFalse(result["meta"]["recommendationApplied"])

    def test_resolution_cannot_force_other_course_historical_or_unknown_reference(self):
        for key, value in [("example-ambiguous", "fake-course-002-A"), ("example-historical", "fake-course-001-A"),
                           ("example-exact", "fake-course-002-A"), ("missing-id", "fake-course-001-A")]:
            with self.subTest(key=key), self.assertRaises(MappingInvalid):
                self.run_mapping(resolutions={key:value})

    def test_duplicate_ids_and_private_fields_redacted(self):
        refs = json.loads(self.body["referencesJson"])
        for bad in ([refs[0], refs[0]], [{**refs[0], "text":"PRIVATE_SECRET"}],
                    [{**refs[0], "author":"PRIVATE_SECRET"}], [{**refs[0], "password":"PRIVATE_SECRET"}],
                    [{**refs[0], "term":{"year":"2026", "semester":"2"}}], [], refs * 17):
            with self.subTest(size=len(bad)), self.assertRaises(MappingInvalid) as caught:
                self.run_mapping(referencesJson=json.dumps(bad))
            self.assertNotIn("PRIVATE_SECRET", str(caught.exception))

    def test_duplicate_json_keys_nan_deep_and_surrogates_not_erased(self):
        for value in ('[{"id":"r1","id":"r2"}]', '[NaN]', '['*33+'0'+']'*33, '["\\ud800"]'):
            with self.subTest(value=value), self.assertRaises(MappingInvalid):
                self.run_mapping(referencesJson=value)
        duplicate = self.body["catalogJson"].replace('"schemaVersion":', '"password":"PRIVATE_SECRET","password":"PRIVATE_SECRET","schemaVersion":')
        with self.assertRaises(MappingInvalid) as caught:
            self.run_mapping(catalogJson=duplicate)
        self.assertNotIn("PRIVATE_SECRET", str(caught.exception))

    def test_both_provided_sources_require_assertions_not_source_verification(self):
        with self.assertRaises(MappingInvalid):
            self.run_mapping(referencesSource="authorized-provided")
        result = self.run_mapping(referencesSource="authorized-provided", rightsConfirmed=True)
        self.assertTrue(result["meta"]["rightsAsserted"])
        self.assertFalse(result["meta"]["sourceVerified"])
        data = json.loads(self.body["catalogJson"])
        data["provenance"]["kind"] = "authorized-provided"
        with self.assertRaises(MappingInvalid):
            self.run_mapping(catalogJson=json.dumps(data))
        data["provenance"]["rightsConfirmed"] = True
        result = self.run_mapping(catalogJson=json.dumps(data))
        self.assertFalse(result["meta"]["catalog"]["sourceVerified"])

    def test_provided_section_and_joint_professor_matching(self):
        ref = json.loads(self.body["referencesJson"])[1]
        ref["sectionId"] = "fake-course-001-A"
        result = self.run_mapping(referencesJson=json.dumps([ref]))
        self.assertEqual(result["items"][0]["basis"], "provided-section")
        data = json.loads(self.body["catalogJson"])
        data["courses"][0]["sections"][0]["professors"].append("가상 B 교수")
        result = self.run_mapping(catalogJson=json.dumps(data), referencesJson=json.dumps([ref]))
        self.assertEqual(result["items"][0]["status"], "unmatched")
        ref["professors"] = ["가상 B 교수", "가상 A 교수"]
        self.assertEqual(self.run_mapping(catalogJson=json.dumps(data), referencesJson=json.dumps([ref]))["items"][0]["status"], "matched")

    def test_too_many_candidates_error_not_truncation_or_false_match(self):
        data = json.loads(self.body["catalogJson"])
        template = data["courses"][1]
        data["courses"] = []
        for i in range(201):
            course = deepcopy(template)
            course.update(id=f"course-{i}", code=f"CODE{i}")
            course["sections"][0]["id"] = f"section-{i}"
            data["courses"].append(course)
        ref = json.loads(self.body["referencesJson"])[0]
        ref.pop("courseCode"); ref["courseName"] = template["name"]
        with self.assertRaises(MappingInvalid):
            self.run_mapping(catalogJson=json.dumps(data), referencesJson=json.dumps([ref]))
        ref["courseCode"] = "CODE200"
        self.assertEqual(self.run_mapping(catalogJson=json.dumps(data), referencesJson=json.dumps([ref]))["items"][0]["status"], "matched")
        data["courses"] = data["courses"][:54]
        ref.pop("courseCode")
        refs = [{**ref, "id":f"reference-{i}"} for i in range(100)]
        with self.assertRaises(MappingInvalid):
            self.run_mapping(catalogJson=json.dumps(data), referencesJson=json.dumps(refs))

    def test_api_no_db_native_login_or_cookies_and_security_boundary(self):
        with TestClient(app) as client, patch("backend.app.main.store", side_effect=AssertionError("No DB access")), \
             patch("backend.app.usaint_python.load_api", side_effect=AssertionError("No school access")), \
             patch("backend.app.main.mapping_gate", LoginGate(limit=100)):
            self.assertEqual(client.get("/api/review-mapping/example").status_code, 200)
            response = client.post("/api/review-mapping/preview", json=self.body)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("set-cookie", response.headers)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(client.post("/api/review-mapping/preview", json=self.body, headers={"Origin":"https://evil.example"}).status_code, 403)
            for changes in ({"password":"PRIVATE_SECRET"}, {"rightsConfirmed":"true"}, {"referencesSource":"unverified"}, {"resolutions":[]}, {"referencesJson":"PRIVATE_SECRET"}):
                response = client.post("/api/review-mapping/preview", json={**self.body, **changes})
                self.assertEqual(response.status_code, 422)
                self.assertNotIn("PRIVATE_SECRET", response.text)

    def test_api_limit_oversized_body_and_missing_example(self):
        with TestClient(app) as client, patch("backend.app.main.mapping_gate", LoginGate(limit=1)):
            self.assertEqual(client.post("/api/review-mapping/preview", json=self.body).status_code, 200)
            response = client.post("/api/review-mapping/preview", json=self.body)
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response.headers["Retry-After"], "60")
            response = client.post("/api/review-mapping/preview", json={**self.body,"catalogJson":"x"*300001})
            self.assertEqual(response.status_code, 413)
            with patch("backend.app.main.example_input", side_effect=OSError("PRIVATE_SECRET")):
                response = client.get("/api/review-mapping/example")
                self.assertEqual(response.status_code, 503)
                self.assertNotIn("PRIVATE_SECRET", response.text)
