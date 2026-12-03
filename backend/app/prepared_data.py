"""Offline, explicit data preparation. No crawling, passwords, automatic activation or fuzzy IDs."""
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
import json
import math
import re
from typing import Annotated, Literal

from pydantic import Field, StrictBool, StrictInt, StrictStr, model_validator
from .data_contracts import Contract, Identifier, Name, Provenance, ReviewReference, Term, fingerprint, map_review, parse_catalog, normalize
from .reviews import RULES_VERSION, analyze_reviews, apply_profiles, validate_reviews
from .storage import dumps, now, save_hash
from .review_embeddings import get_embedder, model_identity, model_revision, analysis_revision
from .academic_constraints import Prerequisite, GeneralDiversity, apply_reviewed_rules
from .schedule_window import START_MINUTE, END_MINUTE, WINDOW_LABEL

PIPELINE_VERSION = 'prepared-data-v1'
Hash = Annotated[StrictStr, Field(pattern=r'^[a-f0-9]{64}$')]


def read_json(raw, *, limit=5_000_000):
    if not isinstance(raw, (bytes, str)) or len(raw.encode() if isinstance(raw, str) else raw) > limit:
        raise ValueError('input too large')
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result: raise ValueError('duplicate JSON field')
            result[key] = value
        return result
    try:
        result = json.loads(raw, object_pairs_hook=pairs, parse_constant=lambda _: (_ for _ in ()).throw(ValueError('nonfinite JSON')))
        # Explicit depth bound before Pydantic, also validates Unicode encoding.
        def visit(value, depth=0):
            if depth > 32: raise ValueError('JSON too deep')
            if isinstance(value, dict):
                for key, item in value.items(): key.encode('utf-8'); visit(item, depth+1)
            elif isinstance(value, list):
                for item in value: visit(item, depth+1)
            elif isinstance(value, str): value.encode('utf-8')
        visit(result)
        return result
    except (RecursionError, UnicodeError) as error:
        raise ValueError('invalid JSON') from error


class ReviewDocument(ReviewReference):
    text: Annotated[StrictStr, Field(min_length=1, max_length=2000)]


class ReviewEnvelope(Contract):
    schemaVersion: Literal['ssu-reviews-v1']
    catalogFingerprint: Hash
    provenance: Provenance
    storageConsent: StrictBool
    reviews: Annotated[list[ReviewDocument], Field(min_length=1, max_length=2000)]

    @model_validator(mode='after')
    def consent(self):
        if not self.storageConsent: raise ValueError('raw text and vector storage consent required')
        if not self.provenance.rightsConfirmed: raise ValueError('review rights required')
        if self.provenance.capturedAt.tzinfo is None: raise ValueError('timezone required')
        if self.provenance.kind == 'usaint-adapter': raise ValueError('school catalog is not a review source')
        ids = [r.id for r in self.reviews]
        if len(ids) != len(set(ids)): raise ValueError('duplicate review IDs')
        if any(not r.text.strip() for r in self.reviews): raise ValueError('blank review')
        return self


class GraduationArea(Contract):
    name: Name
    courseCodes: Annotated[list[Identifier], Field(min_length=1, max_length=500)]
    remainingCredits: Annotated[float, Field(strict=True, ge=0, le=100, allow_inf_nan=False)]
    source: Name


class PersonalPolicy(Contract):
    """Explicit human-reviewed mapping, tied to one exact login snapshot and catalog version.

    An assertion by a local preparer, NOT an independent school eligibility verification.
    Unlisted sections remain unknown. Graduation rows must be verified credit units;
    native audit rows with unknown/count units must never be converted automatically.
    """
    schemaVersion: Literal['ssu-personal-policy-v1']
    catalogFingerprint: Hash
    snapshotFingerprint: Hash
    reviewed: StrictBool
    department: Name
    grade: Annotated[StrictInt, Field(ge=1, le=6)]
    admissionYear: Annotated[StrictInt, Field(ge=2000, le=2100)]
    term: Term
    maxCredits: Annotated[StrictInt, Field(ge=1, le=30)]
    creditLimitSource: Name
    eligibilitySource: Name
    eligibleSectionIds: Annotated[list[Identifier], Field(min_length=1, max_length=5000)]
    completedCourseCodes: Annotated[list[Identifier], Field(max_length=500)] = Field(default_factory=list)
    retakeAllowedCodes: Annotated[list[Identifier], Field(max_length=100)] = Field(default_factory=list)
    graduationAreas: Annotated[list[GraduationArea], Field(max_length=30)] = Field(default_factory=list)
    prerequisites: Annotated[list[Prerequisite], Field(max_length=200)] = Field(default_factory=list)
    requiredCourseGroups: Annotated[dict[Identifier, Name], Field(max_length=500)] = Field(default_factory=dict)
    completedRequiredGroups: Annotated[list[Name], Field(max_length=100)] = Field(default_factory=list)
    generalDiversity: GeneralDiversity | None = None

    @model_validator(mode='after')
    def checked(self):
        if not self.reviewed: raise ValueError('personal rules must be reviewed')
        for items in (self.eligibleSectionIds, self.completedCourseCodes, self.retakeAllowedCodes,
                      [normalize(a.name) for a in self.graduationAreas]):
            if len(items) != len(set(items)): raise ValueError('duplicate policy identity')
        if not set(self.retakeAllowedCodes).issubset(self.completedCourseCodes):
            raise ValueError('retake allowance must identify a completed course')
        if len({r.courseCode for r in self.prerequisites})!=len(self.prerequisites):
            raise ValueError('duplicate prerequisite course')
        if len({normalize(g) for g in self.completedRequiredGroups})!=len(self.completedRequiredGroups):
            raise ValueError('duplicate completed required group')
        codes = [code for area in self.graduationAreas for code in area.courseCodes]
        if len(codes) != len(set(codes)): raise ValueError('overlapping graduation areas need an explicit allocation, not double counting')
        return self


def engine_catalog(catalog):
    """Identity-preserving transformation. Unknown/unsupported sections never enter search."""
    output = []
    for c in catalog.courses:
        sections, blocked = [], []
        for s in c.sections:
            reasons = []
            if s.delivery != 'scheduled': reasons.append('수업 시간 미확인·비동기 수업 미지원')
            if any(m.day > 4 or m.start < START_MINUTE or m.end > END_MINUTE for m in s.meetings): reasons.append('현재 시간표 범위(' + WINDOW_LABEL + ') 밖')
            if s.eligibility.status == 'ineligible': reasons.append(s.eligibility.reason)
            if reasons:
                blocked.append({'sectionId': s.id, 'reasons': reasons}); continue
            sections.append({'id': s.id, 'division': s.division, 'professor': ' / '.join(s.professors),
                'professors': list(s.professors), 'meetings': [m.model_dump() for m in s.meetings],
                'features': None, 'evidenceCount': 0, 'eligibility': s.eligibility.status,
                'scheduleText':s.scheduleText, 'targetText':s.targetText,
                'featureSource': 'missing', 'eligibilitySource': s.eligibility.source})
        output.append({'id': c.id, 'code': c.code, 'name': c.name, 'credits': c.credits,
            'category': c.category, 'description': c.description, 'department':c.department, 'sections': sections,
            'eligible': bool(sections), 'ineligibleReason': '추천 가능한 시간·분반이 없습니다.' if not sections else None,
            'blockedSections': blocked})
    return output


def mapped_reviews(catalog, envelope):
    if envelope.catalogFingerprint != fingerprint(catalog): raise ValueError('catalog version mismatch')
    if (catalog.provenance.kind == 'synthetic') != (envelope.provenance.kind == 'synthetic'):
        raise ValueError('never mix synthetic and non-synthetic sources')
    rows, unresolved = [], []
    for review in envelope.reviews:
        matched = map_review(catalog, review.model_dump(exclude={'text'}))
        if matched['status'] != 'matched':
            unresolved.append({'id': review.id, 'status': matched['status']})
        else:
            rows.append({'id': review.id, 'sectionId': matched['sectionIds'][0], 'text': review.text})
    if unresolved:
        # Atomic rejection: never silently discard the difficult reviews.
        raise ValueError('review identities require exact term/course/professor/section matching')
    # Analyze even unsupported sections; eligibility must not erase review provenance.
    all_sections = [{'id': c.id, 'name': c.name, 'sections': [
        {'id': s.id, 'professor': ' / '.join(s.professors)} for s in c.sections]} for c in catalog.courses]
    cleaned, duplicates = validate_reviews(rows, all_sections, max_reviews=2000)
    return cleaned, duplicates, all_sections


class PreparedStore:
    """Additive tables isolated from old synthetic catalog, users and prior saved records."""
    def __init__(self, store):
        self.store = store
        with store.connection(write=True) as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS prepared_catalogs(
                    id TEXT PRIMARY KEY, source TEXT NOT NULL, data TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS prepared_analyses(
                    id TEXT PRIMARY KEY, catalog_id TEXT NOT NULL REFERENCES prepared_catalogs(id),
                    data TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS prepared_reviews(
                    analysis_id TEXT NOT NULL REFERENCES prepared_analyses(id) ON DELETE CASCADE,
                    id TEXT NOT NULL, section_id TEXT NOT NULL, text TEXT NOT NULL, vector TEXT,
                    PRIMARY KEY(analysis_id,id));
                CREATE TABLE IF NOT EXISTS personal_policies(
                    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                    catalog_id TEXT NOT NULL REFERENCES prepared_catalogs(id),
                    analysis_id TEXT REFERENCES prepared_analyses(id), data TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS journey_preferences(
                    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                    data TEXT NOT NULL, updated_at TEXT NOT NULL);
            ''')

    def import_catalog(self, raw):
        read_json(raw, limit=2_000_000)
        catalog = parse_catalog(raw)
        identifier = fingerprint(catalog)
        with self.store.connection(write=True) as db:
            exists = db.execute('SELECT 1 FROM prepared_catalogs WHERE id=?', (identifier,)).fetchone()
            if not exists and db.execute('SELECT count(*) FROM prepared_catalogs').fetchone()[0] >= 20:
                raise ValueError('prepared catalog quota reached')
            db.execute('INSERT OR IGNORE INTO prepared_catalogs VALUES (?,?,?,?)',
                (identifier, catalog.provenance.kind, dumps(catalog.model_dump(mode='json')), now()))
        return {'catalogFingerprint': identifier, 'courseCount': len(catalog.courses),
            'sectionCount': sum(len(c.sections) for c in catalog.courses), 'cached': bool(exists),
            'source': catalog.provenance.kind, 'sourceVerified': False, 'activatedForStudents': False}

    def catalog(self, identifier):
        with self.store.connection() as db:
            row = db.execute('SELECT data FROM prepared_catalogs WHERE id=?', (identifier,)).fetchone()
        if not row: raise ValueError('prepared catalog not found')
        return parse_catalog(row['data'])

    def analysis(self, identifier, catalog_id):
        with self.store.connection() as db:
            row = db.execute('SELECT data FROM prepared_analyses WHERE id=? AND catalog_id=?', (identifier, catalog_id)).fetchone()
        if not row: raise ValueError('analysis/catalog mismatch')
        return json.loads(row['data'])

    def import_reviews(self, raw, *, analyzer='sbert-hybrid', embedder=None):
        data = read_json(raw)
        envelope = ReviewEnvelope.model_validate_json(dumps(data))
        catalog = self.catalog(envelope.catalogFingerprint)
        rows, duplicates, all_sections = mapped_reviews(catalog, envelope)
        if analyzer not in ('rules', 'sbert-hybrid'): raise ValueError('invalid analyzer')
        revision = getattr(embedder,'analysis_revision',None) or getattr(embedder, 'model_revision', None) or (analysis_revision() if analyzer == 'sbert-hybrid' else 'none')
        model = getattr(embedder, 'model_name', None) or (model_identity() if analyzer == 'sbert-hybrid' else None)
        digest = save_hash({'input': data, 'analyzer': analyzer, 'pipeline': PIPELINE_VERSION,
            'algorithm': RULES_VERSION, 'model': model, 'revision': revision})
        with self.store.connection() as db:
            if db.execute('SELECT 1 FROM prepared_analyses WHERE id=?', (digest,)).fetchone():
                analysis = self.analysis(digest, envelope.catalogFingerprint)
                return {**analysis['meta'], 'cached': True}
        embedder = (embedder or get_embedder()) if analyzer == 'sbert-hybrid' else None
        analysis = analyze_reviews(rows, all_sections, analyzer=analyzer, embedder=embedder,
            source=envelope.provenance.kind, max_reviews=2000)
        vectors = embedder.encode([r['text'] for r in rows]) if embedder else []
        if vectors and (len(vectors) != len(rows) or not 1 <= len(vectors[0]) <= 4096
            or any(len(v) != len(vectors[0]) or any(type(x) not in (int, float) or not math.isfinite(x) for x in v) for v in vectors)):
            raise ValueError('invalid vectors')
        if embedder and not vectors: raise ValueError('missing embedding vectors')
        analysis['meta'].update(analysisId=digest, catalogFingerprint=envelope.catalogFingerprint,
            pipelineVersion=PIPELINE_VERSION, sourceVerified=False, cached=False,
            vectorCount=len(vectors), vectorDimension=len(vectors[0]) if vectors else None,
            duplicatesRemoved=duplicates, provenance=envelope.provenance.model_dump(mode='json'))
        with self.store.connection(write=True) as db:
            exists = db.execute('SELECT 1 FROM prepared_analyses WHERE id=?', (digest,)).fetchone()
            if not exists:
                if db.execute('SELECT count(*) FROM prepared_analyses').fetchone()[0] >= 40: raise ValueError('prepared analysis quota reached')
                db.execute('INSERT INTO prepared_analyses VALUES (?,?,?,?)', (digest, envelope.catalogFingerprint, dumps(analysis), now()))
                db.executemany('INSERT INTO prepared_reviews VALUES (?,?,?,?,?)',
                    [(digest, r['id'], r['sectionId'], r['text'], dumps(vectors[i]) if vectors else None) for i, r in enumerate(rows)])
        return {**analysis['meta'], 'cached': bool(exists)}

    def bind_policy(self, user_id, raw, *, analysis_id=None):
        policy = PersonalPolicy.model_validate_json(dumps(read_json(raw, limit=300_000)))
        catalog = self.catalog(policy.catalogFingerprint)
        if catalog.provenance.kind == 'synthetic': raise ValueError('school policy cannot use synthetic catalog')
        with self.store.connection() as db:
            user = db.execute('SELECT mode,snapshot FROM users WHERE id=?', (user_id,)).fetchone()
        if not user or user['mode'] != 'usaint': raise ValueError('school session required')
        self.check_policy(policy, catalog, json.loads(user['snapshot']))
        if analysis_id: self.analysis(analysis_id, policy.catalogFingerprint)
        with self.store.connection(write=True) as db:
            db.execute('INSERT INTO personal_policies VALUES (?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET '
                'catalog_id=excluded.catalog_id,analysis_id=excluded.analysis_id,data=excluded.data,updated_at=excluded.updated_at',
                (user_id, policy.catalogFingerprint, analysis_id, dumps(policy.model_dump(mode='json')), now()))
        return {'ok': True, 'sourceVerified': False, 'eligibilityVerifiedBySchool': False,
            'message': '검수자 제공 조건 연결. 학교 수강신청 가능·졸업 확정의 독립 검증 아님.'}

    @staticmethod
    def check_policy(policy, catalog, snapshot):
        if catalog.provenance.kind == 'synthetic': raise ValueError('school policy cannot use synthetic catalog')
        if save_hash(snapshot) != policy.snapshotFingerprint: raise ValueError('login snapshot changed')
        if catalog.term != policy.term: raise ValueError('policy/catalog term mismatch')
        if snapshot.get('department') != policy.department or str(snapshot.get('grade')) != str(policy.grade):
            raise ValueError('department/grade unknown or mismatch')
        if snapshot.get('maxCredits') is not None and snapshot['maxCredits'] != policy.maxCredits:
            raise ValueError('credit limit conflicts with school snapshot')
        sections = {s.id for c in catalog.courses for s in c.sections}
        if not set(policy.eligibleSectionIds).issubset(sections): raise ValueError('unknown policy section')
        course_codes = {c.code: c for c in catalog.courses}
        if any(r.courseCode not in course_codes for r in policy.prerequisites):
            raise ValueError('unknown prerequisite target')
        if any(code not in course_codes or course_codes[code].category!='교양필수' for code in policy.requiredCourseGroups):
            raise ValueError('required groups must map current required general courses')
        if policy.generalDiversity and any(code not in course_codes or course_codes[code].category!='교양선택'
                                           for code in policy.generalDiversity.courseAreas):
            raise ValueError('general diversity must map exact current elective courses')
        if any(code not in course_codes or not course_codes[code].category.startswith('교양')
               for a in policy.graduationAreas for code in a.courseCodes): raise ValueError('graduation mapping must identify current general courses')
        # Native grade entries are not all completed courses. Only explicit confirmations apply.
        school_completed = {c['code'] for c in snapshot.get('completedCourses', []) if c.get('status') == 'completed'}
        if not school_completed.issubset(policy.completedCourseCodes): raise ValueError('confirmed school completions omitted')

    def context(self, current):
        with self.store.connection() as db:
            row = db.execute('SELECT * FROM personal_policies WHERE user_id=?', (current['id'],)).fetchone()
        if not row: return None
        policy = PersonalPolicy.model_validate_json(row['data'])
        catalog = self.catalog(row['catalog_id'])
        self.check_policy(policy, catalog, current['snapshot'])
        analysis = self.analysis(row['analysis_id'], row['catalog_id']) if row['analysis_id'] else None
        courses = engine_catalog(catalog)
        if analysis: courses = apply_profiles(courses, analysis)
        completed = set(policy.completedCourseCodes) - set(policy.retakeAllowedCodes)
        eligible = set(policy.eligibleSectionIds)
        for course in courses:
            original = course['sections']
            course['sections'] = [s for s in original if s['id'] in eligible]
            course['eligible'] = bool(course['sections']) and course['code'] not in completed
            course['ineligibleReason'] = ('이미 이수한 과목입니다. 재수강 허용 검수가 필요합니다.' if course['code'] in completed
                else '개인 수강 조건·현재 시간표 범위가 확인된 분반이 없습니다.' if not course['sections'] else None)
        diversity = apply_reviewed_rules(courses, policy)
        areas = [{'name': a.name, 'remainingCredits': a.remainingCredits,
                  'courseIds': [c.id for c in catalog.courses if c.code in a.courseCodes]} for a in policy.graduationAreas]
        return {'catalog': courses, 'creditLimit': policy.maxCredits, 'graduationAreas': areas,
                'graduationDiversity':diversity,
                'meta': {'sample': False, 'academicConnected': True, 'catalogConnected': True,
                    'sourceVerified': False, 'eligibilityVerifiedBySchool': False,
                    'dataVersion': row['catalog_id'], 'term': catalog.term.model_dump(),
                    'featureSource': 'review-'+analysis['meta']['analyzer'] if analysis else 'missing',
                    'embeddingsConnected': bool(analysis and analysis['meta']['embeddingsConnected']),
                    'reviewAnalysis': analysis['meta'] if analysis else None,
                    'analysisId': row['analysis_id'], 'policyVersion': save_hash(policy.model_dump(mode='json')),
                    'creditLimitSource': policy.creditLimitSource,
                    'academicRulesReviewed': bool(policy.prerequisites or policy.requiredCourseGroups or diversity),
                    'warning': '검수자 제공 개설·수강 조건을 사용합니다. 수강 자리·학교 최종 수강 허가·졸업 확정은 보장하지 않습니다.'}}

    def save_preferences(self, user_id, payload):
        with self.store.connection(write=True) as db:
            db.execute('INSERT INTO journey_preferences VALUES (?,?,?) ON CONFLICT(user_id) DO UPDATE SET '
                'data=excluded.data,updated_at=excluded.updated_at', (user_id, dumps(payload), now()))

    def preferences(self, user_id):
        with self.store.connection() as db:
            row = db.execute('SELECT data FROM journey_preferences WHERE user_id=?', (user_id,)).fetchone()
        return json.loads(row['data']) if row else None


def parse_schedule(text):
    """Only explicit clock ranges, never guesses an institution's period-to-clock mapping."""
    if not isinstance(text, str) or not text.strip() or len(text) > 800: raise ValueError('missing schedule')
    text.encode('utf-8')
    chunks = [c.strip() for c in re.split(r'[;\n]+', text) if c.strip()]
    if not 1 <= len(chunks) <= 14: raise ValueError('unsupported schedule')
    meetings = []
    for chunk in chunks:
        match = re.fullmatch(r'([월화수목금토일])(?:요일)?\s*(\d{1,2}):([0-5]\d)\s*[~–-]\s*(\d{1,2}):([0-5]\d)(?:\s*\([^()\n]{1,120}\))?', chunk)
        if not match: raise ValueError('explicit weekday and HH:MM range required')
        day, hour1, minute1, hour2, minute2 = match.groups()
        start, end = int(hour1)*60+int(minute1), int(hour2)*60+int(minute2)
        if not 0 <= start < end <= 1440 or int(hour1) > 23 or int(hour2) > 24 or (int(hour2)==24 and int(minute2)):
            raise ValueError('invalid clock range')
        meeting = {'day': '월화수목금토일'.index(day), 'start': start, 'end': end}
        if any(a['day']==meeting['day'] and a['start']<end and start<a['end'] for a in meetings): raise ValueError('overlapping schedule')
        meetings.append(meeting)
    return meetings


def catalog_from_lookup(raw, *, rights_confirmed=False):
    """Convert an already obtained public lookup response, offline. No request is made here.

    Search results are a subset, NOT a complete term catalog or student eligibility proof.
    Unsupported clock formats are stored as unknown, not guessed or silently discarded.
    """
    value=read_json(raw,limit=2_000_000)
    if not rights_confirmed: raise ValueError('source rights confirmation required')
    if not isinstance(value,dict) or set(value)!={'items','meta'}: raise ValueError('lookup envelope required')
    meta=value['meta'];items=value['items']
    allowed_meta={'year','semester','source','capturedAt','totalMatched','displayed','limited','sourceVerified',
        'catalogConnected','academicConnected','warning','searchBy','query'}
    if not isinstance(meta,dict) or set(meta)-allowed_meta or meta.get('source')!='usaint-public': raise ValueError('lookup metadata required')
    term=Term.model_validate({'year':meta.get('year'),'semester':meta.get('semester')})
    if not isinstance(items,list) or not 1<=len(items)<=200 or meta.get('limited') is not False:
        raise ValueError('truncated or empty search result; obtain an untruncated explicit query')
    if type(meta.get('totalMatched')) is not int or type(meta.get('displayed')) is not int or meta['totalMatched']!=len(items) or meta.get('displayed')!=len(items):
        raise ValueError('lookup counts conflict')
    allowed_row={'id','code','name','division','professor','department','category','credits','timePointsText',
        'scheduleText','targetText','eligibility','scheduleParsed','duplicateIdentity'}
    grouped={};seen=set()
    for row in items:
        if not isinstance(row,dict) or set(row)-allowed_row or row.get('duplicateIdentity') is not False:
            raise ValueError('ambiguous lookup identity')
        if any(row.get(k) is not None and not isinstance(row[k],str) for k in
               ('department','scheduleText','targetText','timePointsText')):
            raise ValueError('invalid optional lookup text')
        code=row.get('code');division=row.get('division');professor=row.get('professor')
        if not all(isinstance(v,str) and v.strip() for v in (code,division,professor)): raise ValueError('missing course identity')
        identity=sha256(f"{term.year}:{term.semester}:{code}:{division}:{professor}".encode()).hexdigest()[:24]
        if row.get('id')!=identity or identity in seen: raise ValueError('lookup identity conflict')
        seen.add(identity)
        schedule=row.get('scheduleText') or ''
        try: meetings=parse_schedule(schedule);delivery='scheduled'
        except ValueError: meetings=[];delivery='unknown'
        course={'id':'school-'+sha256(f'{term.year}:{term.semester}:{code}'.encode()).hexdigest()[:24],
            'code':code,'name':row.get('name'),'category':row.get('category'),
            'credits':row.get('credits'),'department':row.get('department') or '', 'sections':[]}
        if code in grouped and any(grouped[code][key]!=course[key] for key in ('id','name','category','credits','department')):
            raise ValueError('sections disagree about course metadata')
        if code not in grouped: grouped[code]=course
        grouped[code]['sections'].append({'id':identity,'division':division,'professors':[professor],
            'delivery':delivery,'meetings':meetings,'scheduleText':schedule,'targetText':row.get('targetText') or '',
            'eligibility':{'status':'unknown','reason':'개설 검색만으로 개인 수강 가능 여부를 확정하지 않음','source':'usaint-public-lookup'}})
    envelope={'schemaVersion':'ssu-catalog-v1','term':term.model_dump(),
        'provenance':{'kind':'usaint-adapter','capturedAt':meta.get('capturedAt'),'rightsConfirmed':True,
            'label':'명시적 개설 검색 결과의 부분 목록 · 전체 학기 목록/개인 수강 검증 아님'}, 'courses':list(grouped.values())}
    return parse_catalog(dumps(envelope))
