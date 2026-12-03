"""Read-only review import checks. Never loads models, opens a DB or echoes raw data."""
import json
from pydantic import ValidationError

from .data_contracts import fingerprint, map_review
from .prepared_data import ReviewEnvelope, mapped_reviews, read_json

MAX_ISSUES = 50
FIELDS = {'schemaVersion', 'catalogFingerprint', 'provenance', 'kind', 'capturedAt',
          'label', 'rightsConfirmed', 'storageConsent', 'reviews', 'id', 'courseCode',
          'courseName', 'professors', 'term', 'year', 'semester', 'sectionId', 'text'}
MESSAGES = {
    'invalid-json': 'JSON 크기·문법·중복 필드·문자 인코딩을 확인하세요.',
    'schema': '필수 항목·자료형·길이와 허용된 필드만 사용했는지 확인하세요.',
    'rights': '원문 사용 권한을 확인해야 합니다.',
    'consent': '원문·벡터 저장 동의가 필요합니다.',
    'duplicate-id': '다른 행과 강의평 ID가 겹칩니다. 고유 ID로 수정하세요.',
    'blank-text': '강의평 본문은 공백만으로 작성할 수 없습니다.',
    'timezone': '수집 일시에 시간대를 포함하세요.',
    'review-source': '학교 강의 목록은 강의평 원문 출처로 사용할 수 없습니다.',
    'catalog-version': '입력한 강의 목록과 리뷰의 catalogFingerprint가 다릅니다.',
    'source-mismatch': '가상 자료와 실제 제공 자료를 섞을 수 없습니다.',
    'needs-term': '강의평의 수강 연도·학기를 입력하세요.',
    'historical-term': '강의평 학기가 강의 목록 학기와 다릅니다. 자동 연결하지 않습니다.',
    'identifier-conflict': '과목 코드와 과목명이 서로 다른 과목을 가리킵니다.',
    'ambiguous': '여러 분반이 일치합니다. 확인한 sectionId를 입력하세요.',
    'unmatched': '과목·교수 명단·분반 정보가 강의 목록과 일치하지 않습니다.',
    'duplicate-text': '같은 분반의 동일 본문은 등록 시 한 번만 분석됩니다.',
    'import-contract': '등록 규격 검사에 실패했습니다. 식별 정보와 본문 형식을 확인하세요.',
}
ROOT_ERRORS = {
    'raw text and vector storage consent required': ('consent', 'storageConsent'),
    'review rights required': ('rights', 'provenance.rightsConfirmed'),
    'timezone required': ('timezone', 'provenance.capturedAt'),
    'school catalog is not a review source': ('review-source', 'provenance.kind'),
    'duplicate review IDs': ('duplicate-id', 'reviews'),
    'blank review': ('blank-text', 'reviews.text'),
}


def issue(code, *, row=None, field=None):
    return {**{'code': code, 'message': MESSAGES[code]},
            **({'row': row} if row is not None else {}),
            **({'field': field} if field else {})}


def schema_issues(error, data):
    result = []
    # Do not stringify ValidationError: its messages/input may contain private text.
    for item in error.errors(include_input=False, include_context=False, include_url=False):
        location = item['loc']
        row = location[1] + 1 if len(location) > 1 and location[0] == 'reviews' and type(location[1]) is int else None
        field = '.'.join(part for part in location if isinstance(part, str) and part in FIELDS)
        code, root_field = ROOT_ERRORS.get(item['msg'].removeprefix('Value error, '), ('schema', field))
        if code in ('duplicate-id', 'blank-text') and isinstance(data, dict):
            seen = set()
            for index, review in enumerate(data.get('reviews', []), 1):
                if not isinstance(review, dict): continue
                identifier = review.get('id')
                duplicate = isinstance(identifier, str) and identifier in seen
                if isinstance(identifier, str): seen.add(identifier)
                blank = isinstance(review.get('text'), str) and not review['text'].strip()
                if duplicate and code == 'duplicate-id' or blank and code == 'blank-text':
                    result.append(issue(code, row=index, field='reviews.id' if duplicate else 'reviews.text'))
        else:
            result.append(issue(code, row=row, field=root_field))
    return result


def check_reviews(raw, catalog):
    """Validate against an explicit catalog without persisting or activating anything.

    'ok' means import prerequisites only, not permission verification or AI accuracy.
    Diagnostics contain row numbers and fixed codes/messages, never names/IDs/text.
    """
    issues, warnings = [], []
    count, matched_count, duplicates, unique = 0, 0, 0, 0
    try:
        data = read_json(raw)
    except (ValueError, TypeError):
        issues.append(issue('invalid-json'))
        data = None
    if not issues:
        if isinstance(data, dict) and isinstance(data.get('reviews'), list): count = len(data['reviews'])
        try:
            envelope = ReviewEnvelope.model_validate_json(json.dumps(data, ensure_ascii=False))
        except ValidationError as error:
            issues.extend(schema_issues(error, data))
        else:
            if envelope.catalogFingerprint != fingerprint(catalog):
                issues.append(issue('catalog-version', field='catalogFingerprint'))
            if (catalog.provenance.kind == 'synthetic') != (envelope.provenance.kind == 'synthetic'):
                issues.append(issue('source-mismatch', field='provenance.kind'))
            for row, review in enumerate(envelope.reviews, 1):
                match = map_review(catalog, review.model_dump(exclude={'text'}))
                if match['status'] == 'matched': matched_count += 1
                else: issues.append(issue(match['status'], row=row))
            if not issues:
                try:
                    cleaned, duplicates, _ = mapped_reviews(catalog, envelope)
                    unique = len(cleaned)
                    if duplicates: warnings.append(issue('duplicate-text'))
                except ValueError:
                    issues.append(issue('import-contract'))
    return {'ok': not issues, 'reviewCount': count, 'matchedCount': matched_count,
            'uniqueReviewCount': unique, 'duplicatesRemovedOnImport': duplicates,
            'issues': issues[:MAX_ISSUES], 'issueCount': len(issues),
            'issuesTruncated': len(issues) > MAX_ISSUES, 'warnings': warnings,
            'persisted': False, 'analyzed': False, 'sourceVerified': False,
            'message': '등록 전 규격·식별 정보 검사입니다. 출처 권한·실제 추천 정확도 검증이 아니며 DB와 모델은 사용하지 않습니다.'}
