"""User-scoped review corrections. Original reviews/model outputs stay immutable."""
from copy import deepcopy
import json
from .sample_data import FEATURES
from .review_vectors import reference_items
from .storage import dumps, now, save_hash

LEVELS = {'low':.1, 'medium':.5, 'high':.9, 'unknown':None}


class AuditConflict(ValueError):
    pass


def base_version(meta):
    if not meta or not meta.get('fingerprint'):
        raise ValueError('review analysis required')
    return save_hash({key:meta.get(key) for key in (
        'analysisId','batchId','fingerprint','analyzer','algorithmVersion','analysisRevision')})


def review_version(meta):
    return (meta or {}).get('reviewVersion') or (meta or {}).get('analysisId') or (meta or {}).get('fingerprint')


def reviewed_evidence(meta, section, targets, rows):
    """Use reviewed source quotes without contradicting edits via a new model vote."""
    originals={r['id']:r for r in rows if r['sectionId']==section['id']}
    profiles=section['reviewProfile']['featureProfiles']
    groups=[]
    for feature,target in sorted(targets.items(),key=lambda p:-p[1].get('weight',1)):
        wanted=target.get('value')
        if wanted is None or target.get('weight',1)<=0: continue
        profile=profiles[feature]
        items=[]
        for e in profile.get('evidence',[]):
            source=originals.get(e['reviewId'])
            if not source or e['quote'] not in source['text']: continue
            actual=e['value']
            bucket=lambda v:0 if v<.34 else 1 if v<.67 else 2
            items.append({'reviewId':e['reviewId'],'quote':e['quote'],'estimatedValue':actual,
                'relation':'aligned' if bucket(wanted)==bucket(actual) else 'different',
                'method':e['method']})
            if meta.get('privateReviewPilot') or meta.get('privateLocalReviews'):
                term=meta.get('reviewMetadata',{}).get(e['reviewId'],{}).get('term')
                items[-1].update(reviewTerm=term,historical=term!=meta.get('referenceTerm'),
                    professorAttribution='user-specified-unverified')
        groups.append({'feature':feature,'label':FEATURES[feature],'wanted':wanted,
            'actual':profile['value'],'status':profile['status'],'support':profile['support'],
            'reviewStatus':profile.get('reviewStatus'),'items':items[:2]})
    engine = ('reviewed-source-quotes' if any(g.get('reviewStatus') == 'manual' for g in groups)
              else 'stored-analysis-quotes' if meta.get('analyzer') == 'sbert-hybrid'
              else 'analysis-source-quotes')
    return {'status':'ready','groups':groups,
        'referenceItems': reference_items(originals.values()) if not any(g['items'] for g in groups) else [],
        'meta':{
        'engine':engine,'synthetic':meta.get('source')=='synthetic',
        'privateReviewPilot':bool(meta.get('privateReviewPilot')),
        'privateLocalReviews':bool(meta.get('privateLocalReviews')),
        'notice':'현재 적용값과 연결된 원문 근거입니다. 새로운 벡터 검색이나 모델 판정을 수행하지 않습니다.'}}


class ReviewAuditStore:
    def __init__(self, store):
        self.store = store
        from .prepared_data import PreparedStore
        PreparedStore(store)
        with store.connection() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS review_audit_scopes (
                    id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    base_version TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    batch_id TEXT REFERENCES review_batches(id) ON DELETE CASCADE,
                    prepared_id TEXT REFERENCES prepared_analyses(id) ON DELETE CASCADE,
                    UNIQUE(owner_id,base_version));
                CREATE TABLE IF NOT EXISTS review_audit_changes (
                    scope_id TEXT NOT NULL REFERENCES review_audit_scopes(id) ON DELETE CASCADE,
                    section_id TEXT NOT NULL, feature TEXT NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(scope_id,section_id,feature));
                CREATE TABLE IF NOT EXISTS review_audit_history (
                    scope_id TEXT NOT NULL REFERENCES review_audit_scopes(id) ON DELETE CASCADE,
                    revision INTEGER NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(scope_id,revision));
            ''')
            columns={r['name'] for r in db.execute('PRAGMA table_info(review_audit_scopes)')}
            for column,parent in (('batch_id','review_batches'),('prepared_id','prepared_analyses')):
                if column not in columns:
                    db.execute(f'ALTER TABLE review_audit_scopes ADD COLUMN {column} TEXT REFERENCES {parent}(id) ON DELETE CASCADE')

    @staticmethod
    def scope_id(user_id, meta):
        return save_hash({'owner':user_id,'baseVersion':base_version(meta)})

    def state(self, user_id, meta):
        key = self.scope_id(user_id,meta)
        with self.store.connection() as db:
            scope=db.execute('SELECT revision,updated_at FROM review_audit_scopes WHERE id=? AND owner_id=?',
                (key,user_id)).fetchone()
            rows=db.execute('SELECT section_id,feature,data FROM review_audit_changes WHERE scope_id=?', (key,)).fetchall()
            history=db.execute('SELECT revision,data FROM review_audit_history WHERE scope_id=? '
                'ORDER BY revision DESC LIMIT 30', (key,)).fetchall()
        return {'baseVersion':base_version(meta),'revision':scope['revision'] if scope else 0,
            'updatedAt':scope['updated_at'] if scope else None,
            'changes':[{**json.loads(r['data']),'sectionId':r['section_id'],'feature':r['feature']} for r in rows],
            'history':[{'revision':r['revision'],**json.loads(r['data'])} for r in history]}

    def change(self, user_id, meta, catalog, rows, body):
        base=base_version(meta)
        if body['baseVersion'] != base:
            raise AuditConflict('분석 자료가 바뀌었어요. 새로 불러온 뒤 수정해 주세요.')
        section = next((s for c in catalog for s in c['sections'] if s['id']==body['sectionId']),None)
        if section is None or not section.get('reviewProfile') or body['feature'] not in FEATURES:
            raise ValueError('연결된 분석에 없는 수업 또는 항목입니다.')
        level=body['level']
        if level not in (*LEVELS,'automatic'):
            raise ValueError('invalid review level')
        reason=body.get('reason','').strip()
        if level!='automatic' and not 3<=len(reason)<=300:
            raise ValueError('수정 이유를 3~300자로 남겨 주세요.')
        quote=(body.get('quote') or '').strip()
        review_id=body.get('reviewId')
        if LEVELS.get(level) is not None:
            source=next((r for r in rows if r['id']==review_id and r['sectionId']==section['id']),None)
            if not source or not quote or quote not in source['text']:
                raise ValueError('같은 수업의 실제 원문에서 근거를 선택해 주세요.')
        if level in ('unknown','automatic'):
            quote,review_id='',None
        entry={'level':level,'value':LEVELS.get(level),'reason':reason if level!='automatic' else '자동 분석으로 복원',
            'reviewId':review_id,'quote':quote,'updatedAt':now(),'method':'manual-review'}
        key=self.scope_id(user_id,meta)
        with self.store.connection(write=True) as db:
            db.execute('INSERT OR IGNORE INTO review_audit_scopes '
                '(id,owner_id,base_version,revision,updated_at,batch_id,prepared_id) VALUES (?,?,?,?,?,?,?)',
                (key,user_id,base,0,entry['updatedAt'],None if meta.get('analysisId') else meta.get('batchId'),meta.get('analysisId')))
            revision=db.execute('SELECT revision FROM review_audit_scopes WHERE id=? AND owner_id=?', (key,user_id)).fetchone()[0]
            if revision!=body['expectedRevision']:
                raise AuditConflict('다른 탭에서 검수 결과를 수정했어요. 새로 불러온 뒤 다시 확인해 주세요.')
            if level=='automatic':
                db.execute('DELETE FROM review_audit_changes WHERE scope_id=? AND section_id=? AND feature=?',
                    (key,section['id'],body['feature']))
            else:
                db.execute('INSERT INTO review_audit_changes VALUES (?,?,?,?) ON CONFLICT(scope_id,section_id,feature) '
                    'DO UPDATE SET data=excluded.data',(key,section['id'],body['feature'],dumps(entry)))
            db.execute('UPDATE review_audit_scopes SET revision=?,updated_at=? WHERE id=?',
                (revision+1,entry['updatedAt'],key))
            db.execute('INSERT INTO review_audit_history VALUES (?,?,?)',
                (key,revision+1,dumps({**entry,'sectionId':section['id'],'feature':body['feature']})))
        return self.state(user_id,meta)

    def apply(self, user_id, catalog, meta):
        if not meta or not meta.get('fingerprint'):
            return catalog,meta
        state=self.state(user_id,meta)
        if not state['revision']:
            return catalog,meta
        courses=deepcopy(catalog)
        sections={s['id']:s for c in courses for s in c['sections']}
        for change in state['changes']:
            section=sections.get(change['sectionId'])
            if not section or not section.get('reviewProfile'):
                continue
            profile=section['reviewProfile']
            feature=change['feature']
            original=profile['featureProfiles'][feature]
            value=change['value']
            evidence=([{'reviewId':change['reviewId'],'quote':change['quote'],
                'value':value,'method':'manual-review'}] if value is not None else [])
            profile['featureProfiles'][feature]={**original,'value':value,
                'status':'estimated' if value is not None else 'unclear','reviewStatus':'manual',
                'originalValue':original['value'],'support':len(evidence),'evidence':evidence,
                'coverage':round(len(evidence)/max(1,profile['reviewCount']),3)}
            profile['features'][feature]=value
            section['features']=deepcopy(profile['features']) if any(v is not None for v in profile['features'].values()) else None
        version=save_hash({'base':state['baseVersion'],'revision':state['revision']})
        return courses,{**meta,'reviewVersion':version,'reviewAudit':{
            'revision':state['revision'],'changedCount':len(state['changes']),
            'updatedAt':state['updatedAt'],'scope':'current-user-only'}}

    def apply_analysis(self, user_id, analysis):
        catalog=[{'sections':[{'id':p['sectionId'],'reviewProfile':p,'features':p['features']}
                             for p in analysis['profiles'].values()]}]
        catalog,meta=self.apply(user_id,catalog,analysis['meta'])
        return {**analysis,'profiles':{s['id']:s['reviewProfile'] for s in catalog[0]['sections']},'meta':meta}
