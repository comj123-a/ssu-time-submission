"""Partial credit planning from the allowed audit schema, not a graduation verdict.

Observed u-SAINT credit-total labels + 2026-2 academic guide pp.5-6,35,38.
Never convert chapel counts, area counts, thesis/checklist rows or overlap into credits.
No credentials or authenticated native sessions are used here.
"""
import json
import math
import re

from .storage import dumps, now, save_hash
from .credit_limits import calculated_limit

VERSION = 'academic-credit-planning-v2'
GUIDE = 'https://scatch.ssu.ac.kr/공지사항/?slug=2026학년도-2학기-주요-학사제도-안내학사제도'


def required_group(option):
    match=re.match(r'^\[([^\]]+)\]', option or '')
    return match[1] if match else None


def required_scopes(options):
    """Pick at most two distinct public required-course groups, never foreign-track guesses."""
    seen, choices=set(), []
    for name in options:
        group=required_group(name)
        if group and group not in seen:
            seen.add(group);choices.append(name)
        if len(choices)==2:break
    return choices


def numeric(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 5000


def credit_requirements(snapshot):
    """Recognize ONLY credit totals; absent/stale/ambiguous data remains unknown."""
    if snapshot.get('sourceStatus', {}).get('graduation') != 'fresh':
        return []
    result = []
    for row in snapshot.get('requirements', []):
        required, completed = row.get('required'), row.get('completed')
        if not numeric(required) or not numeric(completed) or row.get('unit') == 'count':
            continue
        name, category = row.get('name', ''), row.get('category')
        match = re.fullmatch(r'학부-(교양필수|교양선택|졸업학점)\s+(\d+(?:\.\d+)?)', name)
        major = re.fullmatch(r'학부-(전필\+전선|전필|전기)-.{1,100}\s+(\d+(?:\.\d+)?)', name)
        if row.get('unit') == 'credits' and category in ('교양필수', '교양선택'):
            kind, basis = category, 'explicit-credit-unit'
        elif match and float(match[2]) == required and (
            category == match[1] or match[1] == '졸업학점' and category == '졸업필수 요건'):
            kind, basis = match[1], 'recognized-audit-credit-total'
        elif major and float(major[2]) == required and category == ('전공기초' if major[1]=='전기' else '전공'):
            kind = {'전필+전선':'전공필수·선택','전필':'전공필수','전기':'전공기초'}[major[1]]
            basis = 'recognized-audit-credit-total'
        else:
            continue
        result.append({'name':kind,'requiredCredits':required,'completedCredits':completed,
            'remainingCredits':max(0.0, required-completed),'auditSatisfied':row.get('satisfied'),
            'unitSource':basis,'source':'u-SAINT 졸업사정 학점 항목','sourceVerified':False})
    # Duplicate totals are ambiguous even if their amounts happen to agree.
    return [r for r in result if sum(other['name']==r['name'] for other in result)==1]


def graduation_plan(snapshot, catalog):
    rows = credit_requirements(snapshot)
    graduation = snapshot.get('graduation') or {}
    total = None
    if snapshot.get('sourceStatus', {}).get('graduation') == 'fresh' and all(
        numeric(graduation.get(k)) for k in ('required','completed')):
        total = max(0.0,graduation['required']-graduation['completed'])
    areas = [{'name':r['name'],'remainingCredits':r['remainingCredits'],
        'courseIds':[c['id'] for c in catalog if c['category']==r['name'] and c['eligible']],
        'source':r['source']} for r in rows if r['name'] in ('교양필수','교양선택')]
    unknown = len(snapshot.get('requirements', []))-len(rows)
    return {'creditRequirements':rows,'graduationAreas':areas,'totalRemainingCredits':total,
        'unmappedRequirementCount':max(0,unknown),'graduationFinalVerified':False,
        'nonCreditAndAreaRulesVerified':False,'version':VERSION}


class AcademicPlanningStore:
    def __init__(self, store):
        self.store=store
        with store.connection(write=True) as db:
            db.execute('CREATE TABLE IF NOT EXISTS school_academic_limits('
                'user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,'
                'snapshot_hash TEXT NOT NULL,term TEXT NOT NULL,max_credits INTEGER NOT NULL,'
                'updated_at TEXT NOT NULL)')

    def limit(self, current, term):
        known=current['snapshot'].get('maxCredits')
        if type(known) is int and 1<=known<=40:
            return {'cap':min(30,known),'schoolLimit':known,'userLimit':None,
                'kind':'school-profile','confirmed':True,'source':'학교 조회 한도'}
        with self.store.connection() as db:
            row=db.execute('SELECT * FROM school_academic_limits WHERE user_id=?',(current['id'],)).fetchone()
        if row and row['snapshot_hash']==save_hash(current['snapshot']) and json.loads(row['term'])==term:
            return {'cap':row['max_credits'],'schoolLimit':None,'userLimit':row['max_credits'],
                'kind':'user-confirmed-school','confirmed':True,
                'source':'사용자가 학교에서 확인한 한도 · 자동 조회/독립 검증 아님'}
        calculated = calculated_limit(current['snapshot'], term)
        if calculated:
            return calculated
        return {'cap':30,'schoolLimit':None,'userLimit':None,'kind':'unknown','confirmed':False,
            'source':'계산용 상한 30 · 개인 학교 한도 미확인'}

    def set_limit(self, current, term, credits):
        if credits is not None and (type(credits) is not int or not 1<=credits<=30):
            raise ValueError('invalid school limit')
        known=current['snapshot'].get('maxCredits')
        if credits is not None and type(known) is int and 1<=known<=40 and credits!=known:
            raise ValueError('known school limit cannot be overridden')
        with self.store.connection(write=True) as db:
            if credits is None:
                db.execute('DELETE FROM school_academic_limits WHERE user_id=?',(current['id'],))
            else:
                db.execute('INSERT INTO school_academic_limits VALUES (?,?,?,?,?) '
                    'ON CONFLICT(user_id) DO UPDATE SET snapshot_hash=excluded.snapshot_hash,'
                    'term=excluded.term,max_credits=excluded.max_credits,updated_at=excluded.updated_at',
                    (current['id'],save_hash(current['snapshot']),dumps(term),credits,now()))
        return self.limit(current,term)
