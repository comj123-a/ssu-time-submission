"""Offline contracts only. No real key, API call or user-provided review."""
import io
import json
import unittest
from unittest.mock import Mock, patch
from backend.app.review_api import complete, configuration, ReviewApiUnavailable, ENDPOINT, API_REVISION

ENV={'SSU_ALLOW_EXTERNAL_REVIEW_ANALYSIS':'1','GEMINI_API_KEY':'FICTIONAL_TEST_KEY',
     'SSU_REVIEW_API_MODEL':'gemini-3.6-flash'}


def fake_opener(data):
    opener=Mock()
    opener.open.return_value=io.BytesIO(json.dumps(data).encode())
    return opener


def answer(text='{"claims":[]}'):
    return {'status':'completed','model':ENV['SSU_REVIEW_API_MODEL'],
            'steps':[{'type':'model_output','content':[{'type':'text','text':text}]}]}


class ReviewApiTests(unittest.TestCase):
    def test_no_request_without_explicit_external_transmission_permission(self):
        with patch.dict('os.environ',{**ENV,'SSU_ALLOW_EXTERNAL_REVIEW_ANALYSIS':'0'}), \
             patch('urllib.request.build_opener') as network:
            self.assertFalse(configuration()['ready'])
            with self.assertRaises(ReviewApiUnavailable):complete('task','fictional text',{},200)
            network.assert_not_called()

    def test_missing_key_or_model_does_not_send_anything(self):
        for changes in [{'GEMINI_API_KEY':''},{'SSU_REVIEW_API_MODEL':''},
                        {'SSU_REVIEW_API_MODEL':'https://untrusted.invalid'}]:
            with self.subTest(changes=changes),patch.dict('os.environ',{**ENV,**changes}), \
                 patch('urllib.request.build_opener') as network:
                with self.assertRaises(ReviewApiUnavailable):complete('task','fictional text',{},200)
                network.assert_not_called()

    def test_review_only_body_secret_header_stateless_storage_and_bounded_output(self):
        opener=fake_opener(answer())
        with patch.dict('os.environ',ENV),patch('urllib.request.build_opener',return_value=opener):
            self.assertEqual(complete('TASK','FICTIONAL_REVIEW',{'type':'object'},200),'{"claims":[]}')
        request=opener.open.call_args.args[0]
        self.assertEqual(request.full_url,ENDPOINT)
        self.assertNotIn(ENV['GEMINI_API_KEY'],request.full_url)
        self.assertEqual(request.get_header('X-goog-api-key'),ENV['GEMINI_API_KEY'])
        self.assertEqual(request.get_header('Api-revision'),API_REVISION)
        body=json.loads(request.data)
        self.assertFalse(body['store'])
        self.assertEqual(body['input'],'FICTIONAL_REVIEW')
        self.assertEqual(body['generation_config']['max_output_tokens'],200)
        self.assertNotIn('tools',body)
        self.assertNotIn('previous_interaction_id',body)
        self.assertNotIn(ENV['GEMINI_API_KEY'],request.data.decode())

    def test_blocked_incomplete_wrong_model_and_nontext_outputs_are_not_accepted(self):
        for data in [answer()|{'status':'failed'},answer()|{'model':'other-model'},
                     answer()|{'steps':[]},answer()|{'steps':[{'type':'model_output','content':[
                         {'type':'text','text':'first'},{'type':'text','text':'second'}]}]}]:
            with self.subTest(data=data),patch.dict('os.environ',ENV), \
                 patch('urllib.request.build_opener',return_value=fake_opener(data)):
                with self.assertRaises(ReviewApiUnavailable):complete('task','fictional text',{},200)

    def test_provider_error_body_and_key_are_not_echoed(self):
        opener=Mock();opener.open.side_effect=OSError('FICTIONAL_TEST_KEY PRIVATE_SOURCE')
        with patch.dict('os.environ',ENV),patch('urllib.request.build_opener',return_value=opener):
            with self.assertRaises(ReviewApiUnavailable) as raised:complete('task','fictional text',{},200)
        self.assertNotIn('FICTIONAL_TEST_KEY',str(raised.exception))
        self.assertNotIn('PRIVATE_SOURCE',str(raised.exception))


if __name__=='__main__':unittest.main()
