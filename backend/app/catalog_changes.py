"""Exact-ID, scope-aware school catalog transitions; no school calls or fuzzy matches."""
from copy import deepcopy
import json
import secrets
from .storage import dumps,now,save_hash

FIELDS={'courseName':'과목명','credits':'학점','category':'이수 구분','professors':'교수','division':'분반',
    'meetings':'수업 시간','scheduleText':'강의실·시간 원문','targetText':'수강 대상','delivery':'시간 확인 상태'}


def entries(data):
    if not data:return {}
    memberships={}
    for key,scope in data.get('scopes',{}).items():
        for row in scope['items']:memberships.setdefault(row['id'],set()).add(key)
    return {s['id']:{'id':s['id'],'courseId':c['id'],'courseName':c['name'],'credits':c['credits'],'category':c['category'],
        **{k:deepcopy(s.get(k)) for k in ('professors','division','meetings','scheduleText','targetText','delivery')},
        'scopes':sorted(memberships.get(s['id'],set()))} for c in data['courses'] for s in c['sections']}


def compare(old,new):
    left,right=entries(old),entries(new)
    same_term=bool(old and old['term']==new['term'])
    common=set(old.get('scopes',{})).intersection(new.get('scopes',{})) if same_term else set()
    changes=[]
    if same_term:
        for identifier in sorted(set(left)|set(right)):
            before,after=left.get(identifier),right.get(identifier)
            if before and after:
                fields=[k for k in FIELDS if before.get(k)!=after.get(k)]
                if fields:changes.append({'kind':'changed','id':identifier,'fields':fields,'before':before,'after':after})
            elif after:changes.append({'kind':'added' if common.intersection(after['scopes']) else 'scope-added','id':identifier,'fields':[],'before':None,'after':after})
            else:changes.append({'kind':'removed' if common.intersection(before['scopes']) else 'scope-removed','id':identifier,'fields':[],'before':before,'after':None})
    counts={key:sum(r['kind']==key for r in changes) for key in ('changed','added','removed','scope-added','scope-removed')}
    return {'kind':'initial' if not old else 'term-changed' if not same_term else 'updated','oldVersion':old['version'] if old else None,
        'newVersion':new['version'],'oldTerm':old['term'] if old else None,'newTerm':new['term'],
        'counts':counts,'changes':changes,'fields':FIELDS,
        'notice':'정확히 같은 학교 강의 ID를 비교합니다. 조회 범위에서 사라진 강의는 폐강 확정이 아니며 수강신청 전 학교에서 확인해 주세요.'}


class CatalogChanges:
    def __init__(self,store):
        self.store=store
        with store.connection(write=True) as db:
            db.execute('''CREATE TABLE IF NOT EXISTS catalog_changes(
                id TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                snapshot_hash TEXT NOT NULL,data TEXT NOT NULL,created_at TEXT NOT NULL)''')

    @staticmethod
    def record(db,current,old,new):
        if old and old['version']==new['version']:return None
        value=compare(old,new);identifier=secrets.token_hex(16)
        db.execute('INSERT INTO catalog_changes VALUES (?,?,?,?,?)',(identifier,current['id'],save_hash(current['snapshot']),dumps(value),now()))
        db.execute('DELETE FROM catalog_changes WHERE user_id=? AND id NOT IN (SELECT id FROM catalog_changes WHERE user_id=? ORDER BY rowid DESC LIMIT 10)',(current['id'],)*2)
        return {'id':identifier,'kind':value['kind'],'counts':value['counts']}

    def history(self,current):
        with self.store.connection() as db:
            rows=db.execute('SELECT * FROM catalog_changes WHERE user_id=? ORDER BY rowid DESC LIMIT 10',(current['id'],)).fetchall()
        return [{'id':r['id'],'date':r['created_at'],'sameSnapshot':r['snapshot_hash']==save_hash(current['snapshot']),
            **{k:v for k,v in json.loads(r['data']).items() if k not in ('currentEntries','changes')}} for r in rows]

    def report(self,current,identifier):
        with self.store.connection() as db:
            row=db.execute('SELECT data,created_at FROM catalog_changes WHERE id=? AND user_id=?',(identifier,current['id'])).fetchone()
        if not row:raise ValueError('현재 계정의 변경 기록을 찾지 못했어요.')
        value=json.loads(row['data']);plans=self.store.plans(current['id']);impacts=[]
        changed={c['id']:c for c in value['changes']}
        for plan in plans:
            meta=plan.get('meta',{});version=meta.get('dataVersion')
            if meta.get('sample') or not version:continue
            if value['kind']=='term-changed':
                impacts.append({'planId':plan['id'],'name':plan['name'],'status':'different-term','sections':[]});continue
            if version==value['newVersion']:
                impacts.append({'planId':plan['id'],'name':plan['name'],'status':'current','sections':[]});continue
            # Do not apply another term or unknown catalog version to an old saved plan.
            if version!=value['oldVersion']:
                impacts.append({'planId':plan['id'],'name':plan['name'],'status':'different-version','sections':[]});continue
            affected=[{'id':s['id'],'courseName':s.get('courseName','수업'),'kind':changed[s['id']]['kind'],
                'fields':changed[s['id']]['fields']} for s in plan['plan']['sections'] if s['id'] in changed]
            impacts.append({'planId':plan['id'],'name':plan['name'],'status':'check-required' if affected else 'unchanged-selected-sections','sections':affected})
        return {'id':identifier,'date':row['created_at'],**{k:v for k,v in value.items() if k!='currentEntries'},'planImpacts':impacts,
            'recommendationNotice':'저장한 시간표를 자동 수정하지 않습니다. 관련 변경이 있으면 과목과 조건을 다시 확인하고 추천해 주세요.'}
