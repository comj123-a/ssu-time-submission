"""Explicit opt-in structured model provider. No automatic outbound requests.

Only the review text and the analysis task go to Gemini. No school credentials,
user IDs, course/professor names, grades or timetable data are included.
"""
import json
import os
import re
import urllib.error
import urllib.request

API_REVISION = '2026-05-20'
ENDPOINT = 'https://generativelanguage.googleapis.com/v1beta/interactions'


class ReviewApiUnavailable(RuntimeError):
    pass


def model_name():
    model = os.environ.get('SSU_REVIEW_API_MODEL','').strip()
    if not re.fullmatch(r'gemini-[a-z0-9][a-z0-9.-]{2,100}', model):
        raise ReviewApiUnavailable('외부 분석에 사용할 Gemini 모델 ID를 명시해 주세요.')
    return model


def configuration():
    try:
        model = model_name()
    except ReviewApiUnavailable:
        model = None
    consent = os.environ.get('SSU_ALLOW_EXTERNAL_REVIEW_ANALYSIS') == '1'
    key_present = bool(os.environ.get('GEMINI_API_KEY','').strip())
    return {'provider':'gemini','model':model,'externalTransmissionAllowed':consent,
        'keyConfigured':key_present,'ready':bool(consent and key_present and model),
        'localOnly':False,'revision':'provider-managed/'+str(model),'apiRevision':API_REVISION}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def complete(system, user, schema, max_tokens):
    config = configuration()
    # Consent is checked BEFORE constructing a request or accessing the key.
    if not config['externalTransmissionAllowed']:
        raise ReviewApiUnavailable('외부 원문 전송이 허용되지 않았습니다. 모델 요청을 보내지 않았어요.')
    if not config['ready']:
        raise ReviewApiUnavailable('로컬 환경의 API 키와 명시적인 모델 ID 설정이 필요합니다. 키를 채팅에 보내지 마세요.')
    if type(max_tokens) is not int or not 1 <= max_tokens <= 4096:
        raise ReviewApiUnavailable('잘못된 출력 한도입니다.')
    payload = {'model':config['model'],'system_instruction':system,'input':user,
        'store':False,'generation_config':{'temperature':0,'max_output_tokens':max_tokens},
        'response_format':{'type':'text','mime_type':'application/json','schema':schema}}
    request = urllib.request.Request(ENDPOINT, data=json.dumps(payload,ensure_ascii=False).encode(),
        headers={'Content-Type':'application/json','Api-Revision':API_REVISION,
                 'x-goog-api-key':os.environ['GEMINI_API_KEY'].strip()},method='POST')
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with opener.open(request,timeout=120) as response:
            raw = response.read(1_000_001)
        if len(raw)>1_000_000:
            raise ValueError('oversized model response')
        data = json.loads(raw)
        if data.get('status') != 'completed' or data.get('model') != config['model']:
            raise ValueError('incomplete model response')
        outputs = [part for step in data.get('steps', [])
                   if isinstance(step,dict) and step.get('type')=='model_output'
                   for part in step.get('content', [])]
        parts = [p['text'] for p in outputs if isinstance(p,dict) and p.get('type')=='text'
                 and isinstance(p.get('text'),str)]
        if len(parts)!=1:
            raise ValueError('unexpected model output')
        return parts[0]
    except (OSError, ValueError, KeyError, TypeError, urllib.error.URLError):
        # Never echo provider error bodies, request headers, keys, or source text.
        raise ReviewApiUnavailable('외부 문맥 분석 요청이 실패했어요. 결과를 저장하거나 규칙으로 대체하지 않았습니다.') from None
