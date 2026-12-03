"""Synthetic native-binding substitutes only. Never contact school or use real credentials."""
import asyncio
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch
from fastapi.testclient import TestClient

from backend.app.academic import AcademicUnavailable, academic_status, fetch_academic
from backend.app.main import app, database
from backend.app.storage import Store
from backend.app.usaint_python import points, python_status, UsaintPythonUnavailable, fetch_snapshot


def fake_api():
    general = NS(name="가상 연동 학생", department="가상 학과", grade=2, term=4,
                 rrn="PRIVATE_NATIVE_RECORD", address="PRIVATE_NATIVE_RECORD", mobile_number="PRIVATE_NATIVE_RECORD")
    item = NS(course_code="TEST-001", course_name="가상 수업", credits="3.0", classification="전공필수", grade="A+")
    failed = NS(course_code="TEST-002", course_name="가상 미이수", credits="3.0", classification="교양", grade="F")
    requirement = NS(name="가상 전공 기준", category="전공", requirement=60, calculation=20.0, difference=-40.0, result=False)
    profile = NS(general=AsyncMock(return_value=general))
    grades = NS(grades_by_classification=AsyncMock(return_value=NS(grades=[item, failed])))
    audit = NS(student_info=AsyncMock(return_value=NS(graduation_points=133.0, completed_points=64.0)),
               requirements=AsyncMock(return_value=NS(requirements={"test": requirement})))
    session = NS(to_json=Mock(side_effect=AssertionError("Must never export native sessions")))
    builder = NS(with_password=AsyncMock(return_value=session))
    api = NS(USaintSessionBuilder=Mock(return_value=builder),
             StudentInformationApplicationBuilder=Mock(return_value=NS(build=AsyncMock(return_value=profile))),
             CourseGradesApplicationBuilder=Mock(return_value=NS(build=AsyncMock(return_value=grades))),
             GraduationRequirementsApplicationBuilder=Mock(return_value=NS(build=AsyncMock(return_value=audit))),
             CourseType=NS(BACHELOR="fake-bachelor"))
    return api, builder, general, grades, audit, session


class PythonAdapterTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"SSU_ENABLE_USAINT":"1", "SSU_USAINT_PROVIDER":"python"})
        self.env.start()
        self.api, self.builder, self.general, self.grades, self.audit, self.session = fake_api()
        self.loader = patch("backend.app.usaint_python.load_api", return_value=self.api)
        self.loader.start()
        self.version = patch("backend.app.usaint_python.importlib.metadata.version", return_value="0.16.3")
        self.version.start()

    def tearDown(self):
        self.version.stop(); self.loader.stop(); self.env.stop()

    def test_status_checks_local_binding_without_authentication(self):
        self.assertTrue(academic_status()["enabled"])
        self.assertEqual(academic_status()["provider"], "python-rusaint")
        self.assertFalse(academic_status()["verifiedWithRealAccount"])
        self.api.USaintSessionBuilder.assert_not_called()

    def test_full_direct_profile_uses_allowlist_and_keeps_unknown_limits(self):
        result = fetch_academic("20260001", "FAKE_DIRECT_PASSWORD")
        self.builder.with_password.assert_awaited_once_with("20260001", "FAKE_DIRECT_PASSWORD")
        self.session.to_json.assert_not_called()
        self.assertEqual(result["name"], "가상 연동 학생")
        self.assertEqual(result["sourceStatus"], {"profile":"fresh", "grades":"fresh", "graduation":"fresh"})
        self.assertEqual(result["completedCourses"][0]["credits"], 3.0)
        self.assertEqual(result["completedCourses"][0]["status"], "completed")
        self.assertNotIn('grade', result['completedCourses'][0])
        self.assertEqual(result["completedCourses"][1]["status"], "미이수")
        self.assertEqual(result["requirements"][0]["remaining"], 40.0)
        self.assertEqual(result["requirements"][0]["unit"], "unknown")
        self.assertIsNone(result["maxCredits"])
        self.assertFalse(result["catalogConnected"])
        self.assertNotIn("PRIVATE_NATIVE_RECORD", json.dumps(result))
        self.assertNotIn("FAKE_DIRECT_PASSWORD", json.dumps(result))

    def test_disabled_never_constructs_session(self):
        with patch.dict(os.environ, {"SSU_ENABLE_USAINT":"0"}), self.assertRaises(AcademicUnavailable):
            fetch_academic("20260001", "FAKE_DIRECT_PASSWORD")
        self.api.USaintSessionBuilder.assert_not_called()

    def test_failed_auth_never_queries_profile_and_redacts_native_error(self):
        self.builder.with_password.side_effect = RuntimeError("FAKE_DIRECT_PASSWORD PRIVATE_NATIVE_RECORD")
        with self.assertRaises(AcademicUnavailable) as caught:
            fetch_academic("20260001", "FAKE_DIRECT_PASSWORD")
        self.assertNotIn("FAKE_DIRECT_PASSWORD", str(caught.exception))
        self.api.StudentInformationApplicationBuilder.assert_not_called()

    def test_required_profile_failure_cannot_create_a_success(self):
        self.api.StudentInformationApplicationBuilder.return_value.build.side_effect = RuntimeError("PRIVATE_NATIVE_RECORD")
        with self.assertRaises(AcademicUnavailable):
            fetch_academic("20260001", "FAKE_DIRECT_PASSWORD")

    def test_optional_grade_timeout_and_audit_failure_stay_unknown(self):
        self.grades.grades_by_classification.side_effect = asyncio.TimeoutError("PRIVATE_NATIVE_RECORD")
        self.api.GraduationRequirementsApplicationBuilder.return_value.build.side_effect = RuntimeError("PRIVATE_NATIVE_RECORD")
        result = fetch_academic("20260001", "FAKE_DIRECT_PASSWORD")
        self.assertEqual(result["sourceStatus"], {"profile":"fresh", "grades":"unknown", "graduation":"unknown"})
        self.assertEqual(result["completedCourses"], [])
        self.assertIsNone(result["graduation"]["required"])
        self.assertEqual(result["requirements"], [])

    def test_summary_failure_preserves_audit_rows_without_fabricated_totals(self):
        self.audit.student_info.side_effect = ValueError("PRIVATE_NATIVE_RECORD")
        result = fetch_academic("20260001", "FAKE_DIRECT_PASSWORD")
        self.assertIsNone(result["graduation"]["completed"])
        self.assertEqual(len(result["requirements"]), 1)

    def test_audit_row_failure_preserves_summary_but_not_false_row_success(self):
        self.audit.requirements.side_effect = asyncio.TimeoutError()
        result = fetch_academic("20260001", "FAKE_DIRECT_PASSWORD")
        self.assertEqual(result["graduation"]["required"], 133.0)
        self.assertEqual(result["sourceStatus"]["graduation"], "unknown")

    def test_invalid_required_profile_is_redacted(self):
        self.general.grade = True
        with self.assertRaises(AcademicUnavailable) as caught:
            fetch_academic("20260001", "FAKE_DIRECT_PASSWORD")
        self.assertNotIn("PRIVATE_NATIVE_RECORD", str(caught.exception))

    def test_unsupported_package_or_broken_dll_is_disabled(self):
        with patch("backend.app.usaint_python.importlib.metadata.version", return_value="0.99.0"):
            self.assertFalse(academic_status()["enabled"])
        with patch("backend.app.usaint_python.load_api", side_effect=OSError("PRIVATE_NATIVE_RECORD")):
            setup = python_status()
            self.assertTrue(setup["installed"])
            self.assertFalse(setup["available"])
            self.assertNotIn("PRIVATE_NATIVE_RECORD", json.dumps(setup))

    def test_total_timeout_is_redacted(self):
        with patch("backend.app.usaint_python.read_profile", new=AsyncMock(side_effect=asyncio.TimeoutError("FAKE_DIRECT_PASSWORD"))):
            with self.assertRaises(UsaintPythonUnavailable) as caught:
                fetch_snapshot("20260001", "FAKE_DIRECT_PASSWORD")
        self.assertNotIn("FAKE_DIRECT_PASSWORD", str(caught.exception))

    def test_numeric_conversion_never_invents_or_accepts_nonfinite(self):
        for value in (True, "three", "3학점", "", float("nan"), float("inf"), -1, 5001):
            self.assertIsNone(points(value))
        self.assertEqual(points("3.0"), 3.0)
        self.assertEqual(points(0), 0.0)

    def test_direct_api_success_and_failure_keep_password_out_of_sqlite(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"SSU_DATABASE_PATH": str(Path(temp)/"test.sqlite3")}):
            database.cache_clear()
            try:
                with TestClient(app) as client:
                    response = client.post("/api/auth/usaint", json={"studentId":"20260001", "password":"FAKE_DIRECT_PASSWORD"})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(client.get("/api/academic").json()["name"], "가상 연동 학생")
                    blocked = client.post("/api/recommend", json={"courseIds":["data-structures"]})
                    self.assertEqual(blocked.status_code, 409)
                    self.builder.with_password.side_effect = RuntimeError("FAKE_DIRECT_PASSWORD")
                    response = client.post("/api/auth/usaint", json={"studentId":"20260001", "password":"FAKE_DIRECT_PASSWORD"})
                    self.assertEqual(response.status_code, 503)
                    self.assertNotIn("set-cookie", response.headers)
                    self.assertNotIn("FAKE_DIRECT_PASSWORD", response.text)
                    # Failed refresh preserves the existing confirmed session, not a new success.
                    self.assertEqual(client.get("/api/academic").json()["name"], "가상 연동 학생")
                    with Store(Path(temp)/"test.sqlite3").connection() as db:
                        dump = "\n".join(db.iterdump())
                    self.assertNotIn("FAKE_DIRECT_PASSWORD", dump)
                    self.assertNotIn("PRIVATE_NATIVE_RECORD", dump)
            finally:
                database.cache_clear()
