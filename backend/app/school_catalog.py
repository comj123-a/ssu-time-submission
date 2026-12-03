"""Bounded anonymous course scopes + private student-confirmed planning candidates.

Public target text is NOT an enrollment decision. Unknowns need explicit student review.
No native authenticated sessions, IDs or passwords are needed for this module.
"""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import re
import time

from .academic import academic_status
from .catalog_changes import CatalogChanges
from .academic_planning import AcademicPlanningStore, graduation_plan, required_group
from .course_lookup import CatalogUnavailable, normalize_lectures, safe_text, search_courses
from .academic_constraints import history_status
from .data_contracts import normalize
from .prepared_data import parse_schedule
from .storage import dumps, now, save_hash
from .usaint_python import load_api
from .schedule_window import START_MINUTE, END_MINUTE, WINDOW_LABEL

SCHEDULE_PARSER = 'school-clock-multiday-v2'


def semester(api, value):
    return {'1': api.SemesterType.ONE, '2': api.SemesterType.TWO}[value]


def school_enabled():
    setup = academic_status()
    if not setup['enabled'] or setup.get('provider') != 'python-rusaint':
        raise CatalogUnavailable('학교 조회 모드로 다시 실행해 주세요.')


def string_options(values, limit=100):
    if not isinstance(values, list) or len(values) > limit:
        raise ValueError('invalid school options')
    return list(dict.fromkeys(safe_text(v, 200, required=True) for v in values))


async def read_options(api, profile, year, term):
    app = await api.CourseScheduleApplicationBuilder().build(api.USaintSessionBuilder().anonymous())
    kind = semester(api, term)
    colleges = string_options(await app.collages(year, kind), 20)
    wanted = safe_text(profile.get('department'), 200, required=True)
    preferred = profile.get('college')
    if preferred in colleges:
        colleges = [preferred] + [c for c in colleges if c != preferred]
    match = None
    for college in colleges:
        departments = string_options(await app.departments(year, kind, college), 150)
        matches = [d for d in departments if normalize(d) == normalize(wanted)]
        if len(matches) == 1:
            match = (college, matches[0])
            break
    majors = string_options(await app.majors(year, kind, *match), 30) if match else []
    optional = string_options(await app.optional_elective_categories(year, kind))
    required = string_options(await app.required_electives(year, kind))
    return {'college': match[0] if match else None, 'department': match[1] if match else None,
            'majors': majors, 'optional': optional, 'required': required,
            'year': year, 'semester': term, 'capturedAt': now()}


def fetch_options(profile, year, term):
    school_enabled()
    try:
        return asyncio.run(asyncio.wait_for(read_options(load_api(), profile, year, term), 100))
    except Exception:
        raise CatalogUnavailable('학교 강의 분류를 불러오지 못했어요. 학기·학교 접속 상태를 확인해 주세요.') from None


async def read_scope(api, options, scope, option):
    year, term = options['year'], semester(api, options['semester'])
    builder = api.LectureCategoryBuilder()
    if scope == 'major':
        if not options['college'] or not options['department']:
            raise ValueError('department not matched')
        if option is None and len(options['majors']) == 1:
            option = options['majors'][0]
        if option is not None and option not in options['majors']:
            raise ValueError('unknown major option')
        if option is None and len(options['majors']) > 1:
            raise ValueError('major selection required')
        category = builder.major(options['college'], options['department'], option)
    elif scope == 'optional' and option in options['optional']:
        category = builder.optional_elective(option)
    elif scope == 'required' and option in options['required']:
        category = builder.required_elective(option)
    else:
        raise ValueError('unknown school scope')
    app = await api.CourseScheduleApplicationBuilder().build(api.USaintSessionBuilder().anonymous())
    rows = await app.find_lectures(year, term, category)
    result = normalize_lectures(rows, year, options['semester'], max_rows=500)
    result['meta'].update(scope=scope, option=option)
    return result


def fetch_scope(options, scope, option):
    school_enabled()
    # Verify the choice before constructing a session or contacting school.
    if scope == 'major':
        if not options.get('college') or not options.get('department') or (
            option is not None and option not in options['majors']) or (option is None and len(options['majors']) > 1):
            raise ValueError('학과·전공 분류를 먼저 선택해 주세요.')
    elif scope not in ('optional', 'required') or option not in options[scope]:
        raise ValueError('학교가 제공한 분류에서 선택해 주세요.')
    try:
        return asyncio.run(asyncio.wait_for(read_scope(load_api(), options, scope, option), 70))
    except Exception:
        raise CatalogUnavailable('선택한 분류의 개설 강의를 조회하지 못했어요. 이전 목록은 유지됩니다.') from None


def school_schedule(text):
    """Observed rusaint clock format, with balanced nested room parentheses. No period guesses."""
    if not isinstance(text, str) or not text.strip() or len(text) > 800:
        raise ValueError('missing schedule')
    stripped = []
    for line in text.splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r'\s*((?:[월화수목금토일](?:요일)?\s+)*[월화수목금토일](?:요일)?)\s*(\d{1,2}:[0-5]\d\s*[~–-]\s*\d{1,2}:[0-5]\d)\s*(.*)', line)
        if not match:
            raise ValueError('unsupported schedule')
        room = match[3].strip()
        if room:
            if not room.startswith('(') or not room.endswith(')'):
                raise ValueError('unrecognized room')
            depth = 0
            for i, char in enumerate(room):
                depth += (char == '(') - (char == ')')
                if depth < 0 or (depth == 0 and i < len(room)-1):
                    raise ValueError('unbalanced room')
            if depth:
                raise ValueError('unbalanced room')
        days = [token[0] for token in match[1].split()]
        if len(days) != len(set(days)):
            raise ValueError('duplicate weekday')
        stripped.extend(day + ' ' + match[2] for day in days)
    return parse_schedule('\n'.join(stripped))


def category_name(raw):
    prefix = (raw or '').split('-')[0].strip()
    return {'전필': '전공필수', '전선': '전공선택', '전기': '전공기초',
            '교필': '교양필수', '교선': '교양선택'}.get(prefix, prefix or '분류 미확인')


def subject_code(code):
    # Observed 10-digit lecture IDs: shared 8-digit prefix, last two distinguish sections.
    # Still group ONLY when exact name/credits/department/category also match.
    return code[:8] if re.fullmatch(r'\d{10}', code) else code


def current_term():
    date = datetime.now(timezone(timedelta(hours=9)))
    return {'year': date.year, 'semester': '1' if date.month <= 7 else '2'}


def stale_catalog(data):
    """Public offering cache freshness only, not transcript freshness or eligibility."""
    try:
        captured=datetime.fromisoformat(data['capturedAt'])
        if captured.tzinfo is None:return True
        age=(datetime.now(timezone.utc)-captured).total_seconds()
        return age>=86400 or age < -300
    except (ValueError,KeyError,TypeError):return True


def major_catalog_stale(data):
    """A newer elective lookup must not make older major scopes fresh."""
    majors = [block for block in data.get('scopes', {}).values()
              if block.get('meta', {}).get('scope') == 'major']
    return stale_catalog(data) or not majors or any(stale_catalog(b.get('meta', {})) for b in majors)


def subject_search_key(value):
    return re.sub(r'\s+', '', normalize(value or '')).casefold()


def target_assessment(text, grade):
    """Conservative: only an explicit restricted grade mismatch is a hard block."""
    value = normalize(text or '')
    grades=set()
    for match in re.finditer(r'([1-6](?:\s*[,/~–-]\s*[1-6])*)\s*학년',value):
        expression=match[1]
        for part in re.split(r'[,/]',expression):
            span=re.fullmatch(r'\s*([1-6])\s*[~–-]\s*([1-6])\s*',part)
            if span:
                if int(span[1])>int(span[2]):return 'review','학년 범위 검토가 필요합니다.'
                grades.update(range(int(span[1]),int(span[2])+1))
            else:grades.add(int(part.strip()))
    if '전체학년' in value.replace(' ',''):grades=set()
    restricted = '대상외수강제한' in value.replace(' ', '')
    if grades and type(grade) is int and grade not in grades and restricted:
        return 'blocked', '학교 수강대상에 표시된 학년 제한과 다릅니다.'
    return 'review', '학과·학년·선수과목·재수강 조건은 직접 확인해야 합니다.'


def normalize_catalog(items, term):
    grouped, excluded = {}, []
    for row in items:
        credit, code = row.get('credits'), row['code']
        if not isinstance(credit, (float, int)) or isinstance(credit, bool) or not 0 < credit <= 6:
            excluded.append({'name': row['name'], 'code': code, 'reason': '학점 미확인 또는 현재 지원 범위 밖'})
            continue
        if not row.get('professor'):
            excluded.append({'name': row['name'], 'code': code, 'reason': '교수 미확인'})
            continue
        key = (subject_code(code), row['name'], float(credit), row.get('department'), category_name(row.get('category')))
        cid = 'school-' + save_hash([term, list(key)])[:24]
        course = grouped.setdefault(key, {'id': cid, 'code': subject_code(code), 'name': row['name'],
            'credits': float(credit), 'category': key[-1], 'department': row.get('department') or '',
            'description': '', 'sections': []})
        try:
            meetings, delivery = school_schedule(row.get('scheduleText') or ''), 'scheduled'
        except ValueError:
            meetings, delivery = [], 'unknown'
        course['sections'].append({'id': row['id'], 'division': code[-2:] if re.fullmatch(r'\d{10}', code) else (row.get('division') or code),
            'lectureCode': code, 'divisionText': row.get('division') or '', 'rawCategory': row.get('category') or '',
            'professors': [row['professor']], 'meetings': meetings, 'delivery': delivery,
            'scheduleText': row.get('scheduleText') or '', 'targetText': row.get('targetText') or '',
            'eligibility': {'status': 'unknown', 'source': 'school-target-text', 'reason': '개인 수강 조건 검토 전'}})
    return list(grouped.values()), excluded


class SchoolStore:
    def __init__(self, store):
        self.store = store
        CatalogChanges(store)
        with store.connection(write=True) as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS school_options(
                    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                    snapshot_hash TEXT NOT NULL, data TEXT NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS school_candidates(
                    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                    snapshot_hash TEXT NOT NULL, data TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS school_confirmations(
                    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                    snapshot_hash TEXT NOT NULL, data TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS school_subject_queries(
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    snapshot_hash TEXT NOT NULL, term TEXT NOT NULL, query_hash TEXT NOT NULL,
                    expires REAL NOT NULL, PRIMARY KEY(user_id,query_hash));
            ''')

    def options(self, current, year, term, *, refresh=False):
        digest = save_hash(current['snapshot'])
        with self.store.connection() as db:
            row = db.execute('SELECT * FROM school_options WHERE user_id=?', (current['id'],)).fetchone()
        if row and not refresh and row['snapshot_hash'] == digest and row['expires'] > time.time():
            value = json.loads(row['data'])
            if value['year'] == year and value['semester'] == term:
                return {**value, 'cached': True}
        value = fetch_options(current['snapshot'], year, term)
        with self.store.connection(write=True) as db:
            db.execute('INSERT INTO school_options VALUES (?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET '
                'snapshot_hash=excluded.snapshot_hash,data=excluded.data,expires=excluded.expires',
                (current['id'], digest, dumps(value), time.time()+7200))
        return {**value, 'cached': False}

    def candidates(self, current):
        with self.store.connection() as db:
            row = db.execute('SELECT * FROM school_candidates WHERE user_id=?', (current['id'],)).fetchone()
        if not row or row['snapshot_hash'] != save_hash(current['snapshot']):
            return None
        data = json.loads(row['data'])
        if data.get('scheduleParser') != SCHEDULE_PARSER:
            # Repair old public strings offline in memory, preserving raw data,
            # owner binding and captured time. No account refresh/school request.
            for course in data['courses']:
                for section in course['sections']:
                    try:
                        section['meetings'] = school_schedule(section['scheduleText'])
                        section['delivery'] = 'scheduled'
                    except ValueError:
                        section.update(meetings=[], delivery='unknown')
            data['version'] = save_hash([data['version'], SCHEDULE_PARSER])
            data['scheduleParser'] = SCHEDULE_PARSER
        return data

    def load(self, current, year, term, scope, option):
        before=self.candidates(current)
        options = self.options(current, year, term)
        value = fetch_scope(options, scope, option)
        return self._save_scopes(current, year, term, [value],expected_version=(before or {}).get('version',''))

    def refresh_loaded(self,current):
        before=self.candidates(current)
        if not before:raise ValueError('저장된 학교 과목 목록을 먼저 불러와 주세요.')
        year,term=before['term']['year'],before['term']['semester']
        scopes=[block['meta'] for block in before['scopes'].values() if block['meta']['scope'] in ('major','required','optional')]
        if not scopes:raise ValueError('전공·교양 조회 범위를 먼저 불러와 주세요.')
        options=self.options(current,year,term,refresh=True)
        values=[fetch_scope(options,meta['scope'],meta['option']) for meta in scopes]
        return self._save_scopes(current,year,term,values,replace_search=True,expected_version=before['version'])

    def _save_scopes(self, current, year, term, values, *, general_scopes=None, replace_major=False,replace_search=False,expected_version=None):
        """Validate all fetched blocks before one candidate update; no partial merges."""
        old = self.candidates(current)
        if expected_version is not None and (old or {}).get('version','')!=expected_version:
            raise ValueError('조회 중 과목 목록이 바뀌었어요. 최신 목록을 확인하고 다시 시도해 주세요.')
        same_term = bool(old and old['term'] == {'year': year, 'semester': term})
        scopes = dict(old['scopes']) if same_term else {}
        if replace_major:
            scopes = {k:v for k,v in scopes.items() if v['meta']['scope'] not in ('major','subject-search')}
        if replace_search:
            scopes={k:v for k,v in scopes.items() if v['meta']['scope'] not in ('subject-search','elective-search')}
        for value in values:
            if any(r['duplicateIdentity'] for r in value['items']):
                raise ValueError('같은 강의 식별자가 중복되어 연결하지 않았습니다.')
            key = save_hash([value['meta']['scope'], value['meta']['option']])
            scopes[key] = {'items': value['items'], 'meta': value['meta']}
        if len(scopes) > 20:
            raise ValueError('분류는 최대 20개까지 연결할 수 있어요.')
        by_id = {}
        for block in scopes.values():
            for row in block['items']:
                if row['id'] in by_id and row != by_id[row['id']]:
                    raise ValueError('중복 분류의 강의 정보가 달라요. 학기를 다시 불러와 주세요.')
                by_id[row['id']] = row
        if len(by_id) > 1500:
            raise ValueError('연결할 강의가 너무 많습니다. 필요한 분류만 선택해 주세요.')
        courses, excluded = normalize_catalog(list(by_id.values()), {'year': year, 'semester': term})
        section_groups = {}
        for block in scopes.values():
            group=required_group(block['meta']['option']) if block['meta']['scope']=='required' else None
            if group:
                for row in block['items']:
                    if row['id'] in section_groups and section_groups[row['id']]!=group:
                        raise ValueError('교양필수 교과목군이 서로 달라요.')
                    section_groups[row['id']]=group
        for course in courses:
            groups={section_groups[s['id']] for s in course['sections'] if s['id'] in section_groups}
            if course['category']=='교양필수' and groups:
                if len(groups)!=1:raise ValueError('과목의 교양필수 교과목군 검토가 필요해요.')
                course['requiredGroup']=next(iter(groups))
        # Same subject identifier with conflicting metadata must never be merged arbitrarily.
        codes = [c['code'] for c in courses]
        if len(codes) != len(set(codes)):
            raise ValueError('같은 과목 코드의 이름·학점·분류가 달라 검토가 필요합니다.')
        active = general_scopes if general_scopes is not None else old.get('generalScopes') if same_term else None
        version_input = {'term': [year, term], 'items': sorted(by_id.values(), key=lambda x: x['id']),
                         'scheduleParser': SCHEDULE_PARSER,
                         'scopeMembership': sorted((key, sorted(r['id'] for r in block['items'])) for key, block in scopes.items())}
        if active is not None:
            version_input['generalScopes'] = sorted(active)
        data = {'term': {'year': year, 'semester': term}, 'scopes': scopes, 'courses': courses,
            'scheduleParser': SCHEDULE_PARSER,
            'excluded': excluded, 'version': save_hash(version_input),
            'capturedAt': values[-1]['meta']['capturedAt'] if values else old['capturedAt'],
            'limited': any(v['meta']['limited'] for v in scopes.values())}
        if active is not None:
            data['generalScopes'] = sorted(active)
        with self.store.connection(write=True) as db:
            owner=db.execute('SELECT snapshot FROM users WHERE id=?',(current['id'],)).fetchone()
            latest=self.candidates(current)
            if (not owner or (replace_major and save_hash(json.loads(owner['snapshot']))!=save_hash(current['snapshot']))
                or (latest or {}).get('version')!=(old or {}).get('version')):
                raise ValueError('조회 중 학교 자료가 바뀌었어요. 최신 목록을 확인한 뒤 다시 불러와 주세요.')
            summary=CatalogChanges.record(db,current,old,data)
            data['changeSummary']=summary if summary is not None else (old or {}).get('changeSummary')
            db.execute('INSERT INTO school_candidates VALUES (?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET '
                'snapshot_hash=excluded.snapshot_hash,data=excluded.data,updated_at=excluded.updated_at',
                (current['id'], save_hash(current['snapshot']), dumps(data), now()))
            if replace_major:
                db.execute('DELETE FROM school_subject_queries WHERE user_id=?',(current['id'],))
        return data

    def views(self, current):
        data = self.candidates(current)
        if not data:
            return [], None
        views = []
        for course in data['courses']:
            sections, reasons = [], []
            for section in course['sections']:
                state, reason = target_assessment(section['targetText'], current['snapshot'].get('grade'))
                supported = section['delivery'] == 'scheduled' and bool(section['meetings']) and all(
                    0 <= m['day'] <= 4 and START_MINUTE <= m['start'] < m['end'] <= END_MINUTE for m in section['meetings'])
                section = {**section, 'targetAssessment': state, 'targetReason': reason, 'supported': supported}
                if not supported:
                    reasons.append('시간 미확인 또는 현재 시간표 범위(' + WINDOW_LABEL + ') 밖')
                elif state == 'blocked':
                    reasons.append(reason)
                sections.append(section)
            candidate = any(s['supported'] and s['targetAssessment'] != 'blocked' for s in sections)
            completion = history_status(current['snapshot'], course)
            views.append({**course, 'sections': sections, 'sectionCount': len(sections),
                'eligible': candidate and completion != 'completed',
                'hasGradeRecord': completion in ('uncertain','completed'), 'completionStatus': completion,
                'ineligibleReason': '이미 이수한 과목입니다. 재수강 허용 검수가 필요해요.' if completion=='completed'
                    else None if candidate else ' / '.join(dict.fromkeys(reasons)) or '수강 후보 미확인'})
        return views, data

    def confirm(self, current, version, course_ids, max_credits, *, consent, retakes=False):
        views, data = self.views(current)
        if not consent or not data or data['version'] != version:
            raise ValueError('현재 과목 목록과 수강 후보·학점 한도를 직접 확인해 주세요.')
        if type(max_credits) is not int or not 1 <= max_credits <= 30:
            raise ValueError('계획 학점 한도를 확인해 주세요.')
        known = current['snapshot'].get('maxCredits')
        if known is not None and max_credits > known:
            raise ValueError('학교에서 확인된 학점 한도를 넘을 수 없습니다.')
        lookup = {c['id']: c for c in views}
        def confirmable(course):
            return course['eligible'] or (retakes and course.get('completionStatus')=='completed' and any(
                s['supported'] and s['targetAssessment']!='blocked' for s in course['sections']))
        if not 1 <= len(course_ids) <= 200 or len(course_ids) != len(set(course_ids)) or any(
            cid not in lookup or not confirmable(lookup[cid]) or (lookup[cid]['hasGradeRecord'] and not retakes) for cid in course_ids):
            raise ValueError('수강 후보와 성적기록 과목의 재수강 조건을 확인해 주세요.')
        result = {'version': version, 'courseIds': course_ids, 'maxCredits': max_credits,
            'retakesReviewed': retakes, 'studentConfirmed': True}
        with self.store.connection(write=True) as db:
            db.execute('INSERT INTO school_confirmations VALUES (?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET '
                'snapshot_hash=excluded.snapshot_hash,data=excluded.data,updated_at=excluded.updated_at',
                (current['id'], save_hash(current['snapshot']), dumps(result), now()))
        return result

    def context(self, current):
        views, data = self.views(current)
        if not data:
            return None
        with self.store.connection() as db:
            row = db.execute('SELECT * FROM school_confirmations WHERE user_id=?', (current['id'],)).fetchone()
        if not row or row['snapshot_hash'] != save_hash(current['snapshot']):
            return None
        checked = json.loads(row['data'])
        if checked['version'] != data['version']:
            return None
        allowed = set(checked['courseIds'])
        courses = []
        for c in views:
            course = {**c, 'sections': [{**s, 'professor': ' / '.join(s['professors']), 'features': None,
                'featureSource': 'missing', 'evidenceCount': 0} for s in c['sections']
                if s['supported'] and s['targetAssessment'] != 'blocked']}
            course['eligible'] = bool(course['sections']) and c['id'] in allowed and (
                c['eligible'] or checked.get('retakesReviewed') and c.get('completionStatus')=='completed')
            courses.append(course)
        return {'catalog': courses, 'creditLimit': checked['maxCredits'], 'graduationAreas': [], 'analyzer': 'rules',
            'meta': {'sample': False, 'academicConnected': True, 'catalogConnected': True,
                'dataVersion': data['version'], 'term': data['term'], 'sourceVerified': False,
                'eligibilityVerifiedBySchool': False, 'planningOnly': True, 'featureSource': 'missing',
                'embeddingsConnected': False, 'reviewAnalysis': None, 'analysisId': None,
                'policyVersion': save_hash(checked), 'creditLimitSource': '사용자가 확인한 계획 한도 · 학교 한도 자동 조회 아님',
                'warning': '실제 개설 정보와 사용자 확인 수강 후보로 계산합니다. 강의평 미연결이며 학교 최종 수강 허가·자리·졸업 판정은 미검증입니다.'}}

    def prepare_major(self, current, *, year=None, term=None, refresh=False):
        """Normal student flow. Resolve the native major internally, without a category picker."""
        chosen = {'year':year,'semester':term} if year is not None and term is not None else current_term()
        if (year is None)!=(term is None):raise ValueError('학기와 연도를 함께 선택해 주세요.')
        existing = self.candidates(current)
        if existing and not refresh and not major_catalog_stale(existing) and existing['term']==chosen and any(c['category'].startswith('전공') for c in existing['courses']):
            return existing
        year, term = chosen['year'],chosen['semester']
        options = self.options(current, year, term)
        major = current['snapshot'].get('major')
        majors = [major] if major in options['majors'] else options['majors'] or [None]
        if len(majors)>4:raise ValueError('전공 조회 범위 검토가 필요해요.')
        values=[fetch_scope(options,'major',option) for option in majors]
        active=None
        if existing is None:
            # Reuse fresh public elective blocks after login. Personal constraints are recalculated.
            with self.store.connection() as db:
                previous=db.execute('SELECT data FROM school_candidates WHERE user_id=?',(current['id'],)).fetchone()
            previous=json.loads(previous['data']) if previous else {}
            if previous.get('term')==chosen:
                choices={'required':options['required'],
                         'optional':eligible_elective_scopes(options['optional'],current['snapshot'].get('admissionYear'))}
                retained={key:block for key,block in previous['scopes'].items()
                          if block['meta']['option'] in choices.get(block['meta']['scope'],())
                          and not stale_catalog(block['meta'])}
                values=[*retained.values(),*values]
                if 'generalScopes' in previous:
                    active=set(previous['generalScopes']).intersection(retained)
        return self._save_scopes(current,year,term,values,replace_major=True,general_scopes=active,
                                 expected_version=(existing or {}).get('version',''))

    def search_subject(self, current, query):
        """Name-only bounded lookup for a missing own-department major; never other-term substitution."""
        return self._search_name(current, query, elective=False)

    def search_elective(self, current, query):
        """Explicit name search only; searching a course never adds it as an automatic filler."""
        return self._search_name(current, query, elective=True)

    def _search_name(self, current, query, *, elective):
        query = safe_text(query, 80, required=True)
        if len(query)<2:raise ValueError('과목 이름을 두 글자 이상 입력해 주세요.')
        views,data = self.views(current)
        if not data:raise ValueError('전공 과목을 먼저 준비해 주세요.')
        scope = 'elective-search' if elective else 'subject-search'
        digest = save_hash([scope, subject_search_key(query)])
        category_matches = lambda value: value == '교양선택' if elective else value.startswith('전공')
        matches=lambda values:[c for c in values if (c['eligible'] or c.get('completionStatus') == 'completed') and category_matches(c['category'])
                               and subject_search_key(query) in subject_search_key(c['name'])]
        if matches(views):return {'found':True,'cached':True,'dataVersion':data['version']}
        with self.store.connection() as db:
            row=db.execute('SELECT * FROM school_subject_queries WHERE user_id=? AND query_hash=?',
                           (current['id'],digest)).fetchone()
        if row and row['snapshot_hash']==save_hash(current['snapshot']) and json.loads(row['term'])==data['term'] and row['expires']>time.time():
            return {'found':False,'cached':True,'dataVersion':data['version']}
        department=normalize(current['snapshot'].get('department') or '')
        if not elective and not department:raise ValueError('학과 정보를 먼저 확인해 주세요.')
        result = search_courses(data['term']['year'],data['term']['semester'],'course',query)
        if result['meta']['limited']:raise ValueError('검색 범위가 너무 넓어요. 과목 이름을 더 입력해 주세요.')
        items=[r for r in result['items'] if (elective or normalize(r.get('department') or '')==department)
               and category_matches(category_name(r.get('category'))) and subject_search_key(query) in subject_search_key(r['name'])]
        if items:
            key=save_hash([scope,'name-search'])
            old=data['scopes'].get(key,{}).get('items',[])
            merged={r['id']:r for r in old}
            merged.update({r['id']:r for r in items})
            result['items']=list(merged.values());result['meta'].update(scope=scope,option='name-search')
            data=self._save_scopes(current,data['term']['year'],data['term']['semester'],[result])
        with self.store.connection(write=True) as db:
            db.execute('DELETE FROM school_subject_queries WHERE user_id=? AND expires<=?',(current['id'],time.time()))
            if row or db.execute('SELECT count(*) FROM school_subject_queries WHERE user_id=?',(current['id'],)).fetchone()[0]<50:
                db.execute('INSERT OR REPLACE INTO school_subject_queries VALUES (?,?,?,?,?)',
                           (current['id'],save_hash(current['snapshot']),dumps(data['term']),digest,time.time()+1800))
        return {'found':bool(matches(self.views(current)[0])),'cached':False,'dataVersion':data['version']}

    def planning_context(self, current):
        """A scheduling suggestion, not consent or certified school eligibility.

        User-provided goal credits are checked against known school limits where available.
        An unknown school limit stays unknown: 30 is only this app's technical planning cap.
        """
        views, data = self.views(current)
        if not data:
            return None
        active = data.get('generalScopes')
        active_sections = {row['id'] for key, block in data['scopes'].items()
            if block['meta']['scope'] == 'optional' and (active is None or key in active) for row in block['items']}
        field_sections = {}
        for block in data['scopes'].values():
            if block['meta']['scope'] == 'optional':
                for row in block['items']:
                    field_sections.setdefault(row['id'], set()).add(block['meta']['option'])
        courses = []
        for c in views:
            sections = [{**s, 'professor': ' / '.join(s['professors']), 'features': None,
                    'featureSource': 'missing', 'evidenceCount': 0,
                    'autoEligible': c['category'] == '교양선택' and s['id'] in active_sections,
                    'generalFields': sorted(field_sections.get(s['id'], []))} for s in c['sections']
                    if s['supported'] and s['targetAssessment'] != 'blocked']
            courses.append({**c, 'eligible': c['eligible'] and bool(sections),
                'generalFields': sorted({f for s in sections for f in s['generalFields']}), 'sections': sections})
        limit = AcademicPlanningStore(self.store).limit(current, data['term'])
        cap = limit['cap']
        academic = graduation_plan(current['snapshot'], courses)
        return {'catalog': courses, 'creditLimit': cap, 'graduationAreas': academic['graduationAreas'], 'analyzer': 'rules',
            'meta': {'sample': False, 'academicConnected': True, 'catalogConnected': True,
                'dataVersion': data['version'], 'term': data['term'], 'sourceVerified': False,
                'eligibilityVerifiedBySchool': False, 'planningOnly': True, 'studentConfirmed': False,
                'creditLimitConfirmed': limit['confirmed'], 'featureSource': 'missing',
                'embeddingsConnected': False, 'reviewAnalysis': None, 'analysisId': None,
                'policyVersion': save_hash({'flow':'subject-search-v7-neutral-distribution', 'snapshot':save_hash(current['snapshot']),
                    'catalog':data['version'], 'limit':limit,'academic':academic}),
                'creditLimitSource': limit['source'],'creditLimitKind':limit['kind'],
                'academicPlanning': {**academic,'limit':limit},
                'warning': '수강신청 전 학교 수강 조건을 확인해 주세요.'}}

    def prepare_required(self, current, option):
        """Load one explicitly chosen native required group, not random fillers."""
        data = self.candidates(current)
        if not data:
            raise ValueError('현재 학기의 전공 목록을 먼저 준비해 주세요.')
        year, term = data['term']['year'], data['term']['semester']
        options = self.options(current, year, term)
        if option not in options['required']:
            raise ValueError('현재 학기의 교양필수 분야를 선택해 주세요.')
        key = save_hash(['required', option])
        if key in data['scopes'] and not stale_catalog(data['scopes'][key]['meta']):
            return data
        value = fetch_scope(options, 'required', option)
        return self._save_scopes(current, year, term, [value])

    def elective_options(self, current):
        data = self.candidates(current)
        if not data: raise ValueError('전공 과목을 먼저 준비해 주세요.')
        options = self.options(current, data['term']['year'], data['term']['semester'])
        return {'fields': eligible_elective_scopes(options['optional'], current['snapshot'].get('admissionYear')),
                'term': data['term']}

    def prepare_general(self, current, keywords, *, course_ids=None, goal_credits=None, fields=None):
        """Fetch up to two interest elective scopes; required courses stay explicit.

        Never label a category as a verified graduation requirement for this student.
        Native cohort labels and keywords guide retrieval only; enrollment stays unverified.
        """
        data = self.candidates(current)
        if not data:
            raise ValueError('전공 과목을 먼저 선택해 주세요.')
        if (course_ids is None) != (goal_credits is None):
            raise ValueError('선택 과목과 목표 학점을 함께 보내 주세요.')
        if course_ids is not None:
            context = self.planning_context(current)
            lookup = {c['id']: c for c in context['catalog']}
            cap = context['creditLimit']
            if (type(goal_credits) is not int or not 1 <= goal_credits <= cap
                or not 1 <= len(course_ids) <= 200 or len(course_ids) != len(set(course_ids))
                or any(cid not in lookup or not lookup[cid]['eligible']
                    or not (lookup[cid]['category'].startswith('전공') or lookup[cid]['category'] in ('교양필수','교양선택'))
                    for cid in course_ids)):
                raise ValueError('직접 선택한 과목과 목표 학점을 확인해 주세요.')
            remaining = goal_credits - sum(lookup[cid]['credits'] for cid in course_ids)
            if remaining < 0:
                raise ValueError('목표 학점보다 직접 선택한 학점이 많아요.')
            if remaining == 0:
                return data
        year, term = data['term']['year'], data['term']['semester']
        options = self.options(current, year, term)
        fields = fields or []
        available = eligible_elective_scopes(options['optional'], current['snapshot'].get('admissionYear'))
        if (len(fields) > 3 or len(fields) != len(set(fields)) or any(name not in available for name in fields)):
            raise ValueError('현재 학기의 교양선택 분야를 최대 3개 선택해 주세요.')
        choices = [('optional',name) for name in (fields or elective_scopes(
            options['optional'], keywords, current['snapshot'].get('admissionYear')))]
        values, active = [], []
        for scope,choice in choices:
            key = save_hash([scope, choice])
            active.append(key)
            if key not in data['scopes'] or stale_catalog(data['scopes'][key]['meta']):
                values.append(fetch_scope(options, scope, choice))
        return self._save_scopes(current, year, term, values, general_scopes=active)

    @staticmethod
    def academic_summary(current):
        snapshot = current['snapshot']
        return {key: snapshot.get(key) for key in ('department', 'college', 'major', 'grade', 'admissionYear',
            'sourceStatus', 'graduation', 'requirements', 'maxCredits', 'creditLimitSource')} | {
            'gradeRecordCount': len(snapshot.get('completedCourses', [])), 'graduationFinalVerified': False}


def eligible_elective_scopes(options, admission_year=None):
    """Native cohort buckets, not a personal enrollment or graduation decision."""
    names = [name for name in options if normalize(name) != '전체']
    def cohort(name):
        label = re.sub(r'\s', '', name.split(']')[0]).replace('‘', "'").replace('’', "'")
        if re.search(r"'23이후", label): return 2023, 2100
        if re.search(r"'15이전", label): return 1900, 2015
        if re.search(r"'16-'18", label): return 2016, 2018
        if re.search(r"'19", label): return 2019, 2019
        if re.search(r"'20.*'21~'22", label): return 2020, 2022
        return None
    latest = [name for name in names if cohort(name) == (2023, 2100)]
    # Use the latest public bucket as a search scope when no entrance-year data exists.
    # This does not assert that the student belongs to that curriculum.
    if latest and admission_year is None:
        names = latest
    elif type(admission_year) is int:
        matched = [name for name in names if cohort(name) and cohort(name)[0] <= admission_year <= cohort(name)[1]]
        names = matched if matched else [name for name in names if cohort(name) is None]
    return names


def elective_scopes(options, keywords, admission_year=None):
    """Small retrieval rule, NOT a model or official curriculum/eligibility proof."""
    names = eligible_elective_scopes(options, admission_year)
    query = normalize(keywords)
    expansions = {'글쓰기':['언어','인간'], '심리':['사회','인간'], '경제':['경제','정치'],
        '영화':['문화','예술'], '과학':['과학','기술'], '역사':['문화','인간'], '운동':['건강','자기계발']}
    tokens = [t for t in re.findall(r'[가-힣a-z0-9]+', query) if t]
    for term, related in expansions.items():
        if term in query:
            tokens += related
    score = lambda name: sum(token in normalize(name) for token in set(tokens))
    ranked = sorted(enumerate(names), key=lambda pair: (-score(pair[1]), pair[0]))
    return [name for _, name in ranked[:2]]
