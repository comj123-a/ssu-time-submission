"""Offline, explicit review binding for a live school catalog. Never fetches or authenticates."""
from copy import deepcopy

from .data_contracts import fingerprint, parse_catalog
from .prepared_data import PreparedStore
from .school_catalog import SchoolStore
from .storage import dumps, now, save_hash


def catalog_document(data, *, rights_confirmed=False):
    """Preserve exact school subject/section IDs for the existing review importer."""
    if rights_confirmed is not True:
        raise ValueError('catalog source rights confirmation required')
    document = {
        'schemaVersion': 'ssu-catalog-v1', 'term': data['term'],
        'provenance': {'kind': 'usaint-adapter', 'capturedAt': data['capturedAt'],
            'rightsConfirmed': True,
            'label': '로컬 공개 개설 부분 목록 · 수강/졸업 검증 아님'},
        'courses': [{**{key: c[key] for key in ('id', 'code', 'name', 'credits', 'category', 'department')},
            'sections': [{key: s[key] for key in (
                'id', 'division', 'professors', 'delivery', 'meetings',
                'scheduleText', 'targetText', 'eligibility')} for s in c['sections']]}
            for c in data['courses']],
    }
    return parse_catalog(dumps(document))


def offering_identities(catalog):
    """Exact content comparison, not embeddings/name-only/fuzzy matching."""
    return {s.id: {
        'term': catalog.term.model_dump(),
        'course': {key: getattr(c, key) for key in
            ('id', 'code', 'name', 'credits', 'category', 'department')},
        'section': s.model_dump(mode='json'),
    } for c in catalog.courses for s in c.sections}


class SchoolReviewStore:
    def __init__(self, store):
        self.store = store
        self.prepared = PreparedStore(store)
        self.school = SchoolStore(store)
        with store.connection(write=True) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS school_review_bindings(
                    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                    snapshot_hash TEXT NOT NULL,
                    school_version TEXT NOT NULL,
                    catalog_id TEXT NOT NULL REFERENCES prepared_catalogs(id),
                    analysis_id TEXT NOT NULL REFERENCES prepared_analyses(id),
                    updated_at TEXT NOT NULL);
            """)

    def current_catalog(self, current, *, rights_confirmed=False):
        if current['mode'] != 'usaint':
            raise ValueError('school user required')
        data = self.school.candidates(current)
        if not data:
            raise ValueError('current school catalog required')
        return data, catalog_document(data, rights_confirmed=rights_confirmed)

    def export_catalog(self, current, *, rights_confirmed=False):
        data, catalog = self.current_catalog(current, rights_confirmed=rights_confirmed)
        saved = self.prepared.import_catalog(catalog.model_dump_json())
        return {**saved, 'schoolVersion': data['version'],
            'catalog': catalog.model_dump(mode='json')}

    def bind(self, current, analysis_id):
        data, catalog = self.current_catalog(current, rights_confirmed=True)
        identifier = fingerprint(catalog)
        analysis = self.prepared.analysis(analysis_id, identifier)
        self.check_analysis(analysis, identifier, catalog)
        with self.store.connection(write=True) as db:
            db.execute('INSERT INTO school_review_bindings VALUES (?,?,?,?,?,?) '
                'ON CONFLICT(user_id) DO UPDATE SET snapshot_hash=excluded.snapshot_hash,'
                'school_version=excluded.school_version,catalog_id=excluded.catalog_id,'
                'analysis_id=excluded.analysis_id,updated_at=excluded.updated_at',
                (current['id'], save_hash(current['snapshot']), data['version'],
                 identifier, analysis_id, now()))
        return {'ok': True, 'analysisId': analysis_id, 'catalogFingerprint': identifier,
            'sourceVerified': False, 'eligibilityVerifiedBySchool': False,
            'message': '정확한 개설 목록에 강의평 분석 연결 · 수강/졸업 검증 아님'}

    @staticmethod
    def check_analysis(analysis, catalog_id, catalog):
        meta = analysis['meta']
        if (meta['catalogFingerprint'] != catalog_id
            or meta['source'] != 'authorized-provided'
            or meta['provenance']['kind'] != 'authorized-provided'
            or meta['provenance']['rightsConfirmed'] is not True):
            raise ValueError('authorized non-synthetic review analysis required')
        identities = offering_identities(catalog)
        profiles = analysis['profiles']
        if set(profiles) != set(identities):
            raise ValueError('analysis offering identity mismatch')
        for c in catalog.courses:
            for s in c.sections:
                profile = profiles[s.id]
                if (profile['sectionId'] != s.id or profile['courseId'] != c.id
                    or profile['courseName'] != c.name
                    or profile['professor'] != ' / '.join(s.professors)):
                    raise ValueError('analysis course/professor identity mismatch')

    def unbind(self, current):
        with self.store.connection(write=True) as db:
            db.execute('DELETE FROM school_review_bindings WHERE user_id=?', (current['id'],))
        return {'ok': True, 'message': '이 사용자 추천 연결만 해제 · 분석/원문은 보존'}

    def apply(self, current, context):
        """Allow additive electives only if ALL previously bound identities are unchanged."""
        with self.store.connection() as db:
            row = db.execute('SELECT * FROM school_review_bindings WHERE user_id=?',
                (current['id'],)).fetchone()
        if not row:
            return context
        if row['snapshot_hash'] != save_hash(current['snapshot']):
            return context
        try:
            _, catalog = self.current_catalog(current, rights_confirmed=True)
            bound = self.prepared.catalog(row['catalog_id'])
            before, after = offering_identities(bound), offering_identities(catalog)
            if any(after.get(key) != value for key, value in before.items()):
                return context
            analysis = self.prepared.analysis(row['analysis_id'], row['catalog_id'])
            self.check_analysis(analysis, row['catalog_id'], bound)
        except (ValueError, KeyError):
            # Stale/incompatible data never becomes a match by name or a fabricated score.
            return context
        output = deepcopy(context)
        known_sections = known_features = 0
        for course in output['catalog']:
            for section in course['sections']:
                profile = analysis['profiles'].get(section['id'])
                if profile is None:
                    continue  # Newly added, unreviewed electives stay missing.
                section['features'] = profile['features'] if any(
                    v is not None for v in profile['features'].values()) else None
                section['evidenceCount'] = profile['reviewCount']
                section['reviewProfile'] = profile
                section['featureSource'] = 'review-' + analysis['meta']['analyzer'] if section['features'] else 'missing'
                known_sections += bool(section['features'])
                known_features += sum(v is not None for v in profile['features'].values())
        output['meta'].update(
            analysisId=row['analysis_id'], reviewAnalysis=analysis['meta'],
            featureSource='review-' + analysis['meta']['analyzer'] if known_features else 'missing',
            embeddingsConnected=analysis['meta']['embeddingsConnected'],
            reviewConnection={'reviewCatalogFingerprint': row['catalog_id'],
                'boundSchoolVersion': row['school_version'],
                'knownSectionCount': known_sections, 'knownFeatureCount': known_features,
                'sourceVerified': False},
            policyVersion=save_hash({'planningPolicy': context['meta']['policyVersion'],
                'analysisId': row['analysis_id'], 'reviewCatalog': row['catalog_id']}),
            warning='강의평 성향은 실험적 추정입니다. 수강신청 전 학교 수강 조건을 확인해 주세요.')
        return output
