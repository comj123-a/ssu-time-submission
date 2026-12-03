"""Internal bridge contract via local mock transport. No real school login."""
import json
import os
import unittest
from unittest.mock import patch
import httpx

from backend.app.academic import AcademicBusy, AcademicUnavailable, LoginGate, academic_status, fetch_academic


class AcademicTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"SSU_USAINT_PROVIDER":"bridge","SSU_ENABLE_USAINT":"1","SSU_USAINT_ADAPTER_URL":"http://127.0.0.1:8766",
                                          "SSU_USAINT_ADAPTER_KEY":"internal-test-key-"*3})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def fetch(self, response):
        calls = []
        real_client = httpx.Client
        def handler(request):
            calls.append(request)
            return response
        def factory(**kwargs):
            self.assertFalse(kwargs["trust_env"])
            self.assertFalse(kwargs["follow_redirects"])
            self.assertEqual(kwargs["timeout"],90)
            return real_client(**kwargs,transport=httpx.MockTransport(handler))
        with patch("backend.app.academic.httpx.Client",side_effect=factory):
            result = fetch_academic("12345678","fake-test-password")
        self.assertEqual(len(calls),1)
        self.assertEqual(str(calls[0].url),"http://127.0.0.1:8766/snapshot")
        self.assertEqual(json.loads(calls[0].content)["studentId"],"12345678")
        self.assertTrue(calls[0].headers["authorization"].startswith("Bearer "))
        return result

    def test_disabled_or_unsafe_address_never_sends_credentials(self):
        for address in ["https://127.0.0.1:8766","http://example.com:8766","http://127.0.0.1:bad",
                        "http://secret@localhost:8766","http://localhost:8766/?x=1","http://localhost:8766/snapshot",
                        "http://localhost","http://[invalid", ""]:
            with self.subTest(address=address),patch.dict(os.environ,{"SSU_USAINT_ADAPTER_URL":address}):
                self.assertFalse(academic_status()["enabled"])
                with patch("backend.app.academic.httpx.Client") as client,self.assertRaises(AcademicUnavailable):
                    fetch_academic("12345678","fake-test-password")
                client.assert_not_called()
        for key,value in [("SSU_ENABLE_USAINT","0"),("SSU_USAINT_ADAPTER_KEY","short")]:
            with patch.dict(os.environ,{key:value}),self.assertRaises(AcademicUnavailable):
                fetch_academic("12345678","fake-test-password")

    def test_partial_profile_stays_unknown_and_never_mixes_catalog(self):
        result = self.fetch(httpx.Response(200,json={"source":"usaint","profile":{"name":"가상 테스트 학생"}}))
        self.assertIsNone(result["maxCredits"])
        self.assertIsNone(result["graduation"]["required"])
        self.assertEqual(result["sourceStatus"]["graduation"],"unknown")
        self.assertFalse(result["catalogConnected"])
        self.assertFalse(academic_status()["verifiedWithRealAccount"])

    def test_nested_unknown_fields_are_not_retained(self):
        result = self.fetch(httpx.Response(200,json={"source":"usaint","password":"fake-test-password","profile":{
            "name":"가상 테스트 학생","password":"fake-test-password","address":"private",
            "graduation":{"required":133,"completed":64,"password":"fake-test-password"},
            "completedCourses":[{"code":"TEST","name":"가상 과목","credits":3,"password":"fake-test-password"}],
            "requirements":[{"name":"가상 전공","required":60,"completed":20,"remaining":40,"satisfied":False,"password":"fake-test-password"}],
            "sourceStatus":{"profile":"fresh","password":"fake-test-password"}}}))
        rendered=json.dumps(result,ensure_ascii=False)
        self.assertNotIn("password",rendered);self.assertNotIn("private",rendered)
        self.assertEqual(result["graduation"]["required"],133)
        self.assertEqual(result["requirements"][0]["remaining"],40)

    def test_invalid_json_profiles_and_status_errors_are_generic(self):
        responses=[httpx.Response(302,headers={"location":"https://example.com"}),httpx.Response(401),httpx.Response(500),
                   httpx.Response(200,text="not json"),httpx.Response(200,json=[]),
                   httpx.Response(200,json={"source":"sample","profile":{"name":"fake"}}),
                   httpx.Response(200,json={"source":"usaint","profile":{"name":42}}),
                   httpx.Response(200,json={"source":"usaint","profile":{"name":"fake","maxCredits":True}}),
                   httpx.Response(200,json={"source":"usaint","profile":{"name":"fake","graduation":{"required":-1}}}),
                   httpx.Response(200,content=b'x'*512_001)]
        for response in responses:
            with self.subTest(response=response),self.assertRaises(AcademicUnavailable) as caught:
                self.fetch(response)
            self.assertNotIn("fake-test-password",str(caught.exception))

    def test_transport_failure_is_generic(self):
        with patch("backend.app.academic.httpx.Client",side_effect=httpx.ConnectError("fake-test-password")):
            with self.assertRaises(AcademicUnavailable) as caught:
                fetch_academic("12345678","fake-test-password")
        self.assertNotIn("fake-test-password",str(caught.exception))

    def test_login_gate_limits_attempts_without_storing_identity(self):
        now = [0.0]
        gate = LoginGate(limit=2,window=300,clock=lambda:now[0])
        with gate.attempt():
            with self.assertRaises(AcademicBusy):
                with gate.attempt():
                    self.fail('Concurrent login admitted')
        with self.assertRaises(ValueError):
            with gate.attempt():
                raise ValueError('Simulated failed login')
        self.assertFalse(gate.active)
        with self.assertRaises(AcademicBusy):
            with gate.attempt():
                self.fail('Too many logins admitted')
        self.assertEqual(list(gate.attempts),[0.0,0.0])
        now[0] = 300
        with gate.attempt():
            self.assertTrue(gate.active)
        self.assertFalse(gate.active)


if __name__ == '__main__':
    unittest.main()
