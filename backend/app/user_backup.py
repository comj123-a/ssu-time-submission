"""Account-scoped portable data. No SQL/schema/authentication state from uploaded files."""
from copy import deepcopy
import json
import math
import secrets
import sqlite3
import time
from .storage import dumps,now,save_hash
from .request_limits import validate_json
from .prepared_data import PreparedStore
from .data_contracts import parse_catalog,fingerprint
from .school_catalog import SchoolStore
from .school_reviews import SchoolReviewStore
from .academic_planning import AcademicPlanningStore
from .local_school_reviews import LocalSchoolReviews,local_sources
from .review_pilot import parse_document
from .review_audit import ReviewAuditStore,base_version
from .review_evaluation import EvaluationStore
from .evaluation_metrics import LABELS
from .sample_data import FEATURES
from .review_vectors import vector_blob
from .recommendation_observatory import Observatory,REASONS
from .catalog_changes import CatalogChanges
from .observatory_contracts import validate_record

MAX_BYTES=20_000_000
OWNER='@current-user'
OWN={'preferences':'user_id','journey_preferences':'user_id','plans':'user_id',
    'review_batches':'owner_id','school_candidates':'user_id','school_confirmations':'user_id',
    'school_academic_limits':'user_id','personal_policies':'user_id','school_review_bindings':'user_id',
    'local_school_review_bindings':'user_id','review_audit_scopes':'owner_id',
    'local_review_documents':'user_id','evaluation_references':'user_id','evaluation_runs':'user_id',
    'recommendation_receipts':'user_id','recommendation_feedback':'user_id','recommendation_timings':'user_id','benchmark_runs':'user_id','catalog_changes':'user_id'}
CHILD={'reviews':('batch_id','review_batches'),'embeddings':('batch_id','review_batches'),
    'local_review_rows':('batch_id','review_batches'),
    'prepared_reviews':('analysis_id','prepared_analyses'),
    'review_audit_changes':('scope_id','review_audit_scopes'),
    'review_audit_history':('scope_id','review_audit_scopes')}
ORDER=('prepared_catalogs','prepared_analyses','prepared_reviews','review_batches','reviews','embeddings',
    'local_review_rows','local_review_documents','school_candidates','school_confirmations','school_academic_limits',
    'personal_policies','school_review_bindings','local_school_review_bindings','review_audit_scopes',
    'review_audit_changes','review_audit_history','evaluation_references','evaluation_runs','plans','preferences','journey_preferences',
    'recommendation_receipts','recommendation_feedback','recommendation_timings','benchmark_runs','catalog_changes')
NEW_TABLES={'recommendation_receipts','recommendation_feedback','recommendation_timings','benchmark_runs','catalog_changes'}
JSON_COLUMNS={'data','analysis','vector','labels','snapshot','report','term'}
MAPPED={'prepared_analyses','review_batches','review_audit_scopes','evaluation_runs','plans',*NEW_TABLES}


class BackupConflict(ValueError):pass


def academic_hash(snapshot):return save_hash({k:v for k,v in snapshot.items() if k!='capturedAt'})


def safe_json(raw):
    if not isinstance(raw,str):raise ValueError('백업의 JSON 필드를 확인해 주세요.')
    validate_json(raw.encode('utf-8'),32)
    return json.loads(raw)


def sanitize(value):
    if isinstance(value,list):return [sanitize(v) for v in value]
    if isinstance(value,dict):
        return {k:False if k in ('sourceVerified','eligibilityVerifiedBySchool','labelsIndependentlyVerified','schoolVerified') else sanitize(v) for k,v in value.items()}
    return value


class UserBackup:
    def __init__(self,store,*,worker=None):
        self.store=store;self.worker=worker
        PreparedStore(store);SchoolStore(store);SchoolReviewStore(store);AcademicPlanningStore(store)
        LocalSchoolReviews(store);ReviewAuditStore(store);EvaluationStore(store)
        Observatory(store);CatalogChanges(store)
        with store.connection(write=True) as db:
            db.execute('''CREATE TABLE IF NOT EXISTS backup_previews(
                token TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                archive TEXT,base_digest TEXT NOT NULL,summary TEXT NOT NULL,
                result TEXT,expires REAL NOT NULL)''')
        with store.connection() as db:
            self.columns={t:[dict(r) for r in db.execute('PRAGMA table_info('+t+')')] for t in ORDER}

    def collect(self,current,db):
        data={t:[] for t in ORDER}
        for table,column in OWN.items():
            data[table]=[dict(r) for r in db.execute(f'SELECT * FROM {table} WHERE {column}=? ORDER BY rowid',(current['id'],))]
        batch_ids={r['id'] for r in data['review_batches']}
        shared=[]
        for scope in data['review_audit_scopes']:
            if scope['batch_id'] and scope['batch_id'] not in batch_ids:
                row=db.execute('SELECT * FROM review_batches WHERE id=?',(scope['batch_id'],)).fetchone()
                if not row:continue
                if row['owner_id'] is not None or row['source']!='synthetic':raise ValueError('다른 계정의 분석은 백업하지 않아요.')
                data['review_batches'].append(dict(row));batch_ids.add(row['id']);shared.append(row['id'])
        analysis_ids={r['analysis_id'] for t in ('personal_policies','school_review_bindings') for r in data[t] if r['analysis_id']}
        analysis_ids|={r['prepared_id'] for r in data['review_audit_scopes'] if r['prepared_id']}
        for identifier in sorted(analysis_ids):
            row=db.execute('SELECT * FROM prepared_analyses WHERE id=?',(identifier,)).fetchone()
            if not row:raise ValueError('연결된 분석 자료가 없어요.')
            data['prepared_analyses'].append(dict(row))
        catalog_ids={r['catalog_id'] for t in ('personal_policies','school_review_bindings','prepared_analyses') for r in data[t]}
        for identifier in sorted(catalog_ids):
            row=db.execute('SELECT * FROM prepared_catalogs WHERE id=?',(identifier,)).fetchone()
            if not row:raise ValueError('연결된 개설 자료가 없어요.')
            data['prepared_catalogs'].append(dict(row))
        for table,(column,parent) in CHILD.items():
            for row in data[parent]:
                data[table].extend(dict(r) for r in db.execute(f'SELECT * FROM {table} WHERE {column}=? ORDER BY rowid',(row['id'],)))
        # Older connected batches predate the owner-scoped document table.
        wanted={identifier for r in data['review_batches'] for identifier in json.loads(r['analysis'])['meta'].get('sourceIds',[])}
        known={r['id'] for r in data['local_review_documents']}
        for identifier,document in local_sources().items():
            if identifier in wanted and identifier not in known:
                data['local_review_documents'].append({'user_id':current['id'],'id':identifier,'data':document.model_dump_json()})
        for table,column in OWN.items():
            for row in data[table]:row[column]=OWNER
        for row in data['review_batches']:
            row['request_id']=row['request_hash']=None
        for row in data['plans']:
            row['request_id']=row['request_hash']=None
        origin={'mode':current['mode'],'snapshotHash':save_hash(current['snapshot']),'academicHash':academic_hash(current['snapshot'])}
        return {'origin':origin,'data':data,'sharedBatches':shared}

    def export(self,current):
        with self.store.connection() as db:
            db.execute('BEGIN')
            core={'schemaVersion':'ssu-user-backup-v1','createdAt':now(),**self.collect(current,db)}
        archive={**core,'checksum':save_hash(core)}
        if len(dumps(archive).encode())>MAX_BYTES:raise ValueError('백업이 20MB를 넘어요. 보관 분석·평가 이력을 정리해 주세요.')
        return archive

    def state_digest(self,current,db):return save_hash(self.collect(current,db))

    def validate(self,archive):
        if not isinstance(archive,dict) or set(archive)!={'schemaVersion','createdAt','origin','data','sharedBatches','checksum'}:raise ValueError('SSU-TIME 백업 파일을 선택해 주세요.')
        if archive['schemaVersion']!='ssu-user-backup-v1' or save_hash({k:v for k,v in archive.items() if k!='checksum'})!=archive['checksum']:raise ValueError('백업 버전 또는 손상 검사를 통과하지 못했어요.')
        if len(dumps(archive).encode())>MAX_BYTES:raise ValueError('백업 파일은 20MB 이하여야 해요.')
        if not isinstance(archive['origin'],dict) or set(archive['origin'])!={'mode','snapshotHash','academicHash'} or archive['origin']['mode'] not in ('sample','usaint'):raise ValueError('백업 계정 종류를 확인해 주세요.')
        if not all(isinstance(archive['origin'][k],str) and len(archive['origin'][k])==64 for k in ('snapshotHash','academicHash')):raise ValueError('학사 자료 식별자를 확인해 주세요.')
        if not isinstance(archive['data'],dict) or set(archive['data'])-set(ORDER) or set(ORDER)-set(archive['data'])-NEW_TABLES:raise ValueError('백업의 데이터 종류가 맞지 않아요.')
        for table in NEW_TABLES:archive['data'].setdefault(table,[])
        total=0
        for table,rows in archive['data'].items():
            if not isinstance(rows,list) or len(rows)>20000:raise ValueError('백업의 자료 개수가 너무 많아요.')
            total+=len(rows)
            columns={r['name']:r for r in self.columns[table]}
            seen=set();pk=[r['name'] for r in self.columns[table] if r['pk']]
            for row in rows:
                if not isinstance(row,dict) or set(row)!=set(columns):raise ValueError('백업의 자료 필드가 맞지 않아요.')
                key=dumps([row[k] for k in pk])
                if key in seen:raise ValueError('중복된 백업 자료가 있어요.')
                seen.add(key)
                for name,value in row.items():
                    col=columns[name]
                    if value is None:
                        if col['notnull'] or col['pk']:raise ValueError('백업의 필수 자료가 없어요.')
                    elif col['type']=='TEXT':
                        if not isinstance(value,str) or len(value)>2_000_000:raise ValueError('백업의 문자 필드를 확인해 주세요.')
                        if name in JSON_COLUMNS:safe_json(value)
                    elif type(value) not in (int,float) or not math.isfinite(value) or col['type']=='INTEGER' and type(value) is not int:raise ValueError('백업의 숫자 필드를 확인해 주세요.')
                if table in OWN and row[OWN[table]]!=OWNER:raise ValueError('다른 계정 자료를 지정할 수 없어요.')
        if total>35000:raise ValueError('백업의 전체 자료 개수가 너무 많아요.')
        batches={r['id']:r for r in archive['data']['review_batches']}
        if not isinstance(archive['sharedBatches'],list) or any(not isinstance(i,str) or i not in batches or batches[i]['source']!='synthetic' for i in archive['sharedBatches']):raise ValueError('공용 예제 분석 정보를 확인해 주세요.')
        for row in archive['data']['prepared_catalogs']:
            if fingerprint(parse_catalog(row['data']))!=row['id']:raise ValueError('개설 자료 식별자가 맞지 않아요.')
        for row in archive['data']['local_review_documents']:
            if save_hash(parse_document(row['data']).model_dump(mode='json'))!=row['id']:raise ValueError('보관 원문 식별자가 맞지 않아요.')
        for row in archive['data']['review_batches']:
            analysis=safe_json(row['analysis']);self.check_analysis(analysis)
            if row['analyzer']!=analysis['meta']['analyzer'] or row['fingerprint']!=analysis['meta']['fingerprint']:raise ValueError('분석 묶음 정보가 맞지 않아요.')
        for row in archive['data']['prepared_analyses']:self.check_analysis(safe_json(row['data']))
        analyses={r['id']:safe_json(r['analysis']) for r in archive['data']['review_batches']}
        prepared={r['id']:safe_json(r['data']) for r in archive['data']['prepared_analyses']}
        for table,parent,key in (('reviews',analyses,'batch_id'),('local_review_rows',analyses,'batch_id'),('prepared_reviews',prepared,'analysis_id')):
            for row in archive['data'][table]:
                if row[key] not in parent or row['section_id'] not in parent[row[key]]['profiles'] or not row['text'].strip() or len(row['text'])>2000:raise ValueError('강의평 원문과 수업 연결이 맞지 않아요.')
        for table in ('embeddings','local_review_rows','prepared_reviews'):
            for row in archive['data'][table]:
                if row.get('vector') is None:continue
                vector=safe_json(row['vector'])
                if not isinstance(vector,list) or not 1<=len(vector)<=4096 or any(type(v) not in (int,float) or not math.isfinite(v) for v in vector):raise ValueError('임베딩 벡터가 올바르지 않아요.')
                if table=='local_review_rows' and len(vector)!=384:raise ValueError('개인 연결 벡터는 384차원이어야 해요.')
                if len(vector)==384:vector_blob(vector)
                if table=='embeddings' and len(vector)!=row['dimension']:raise ValueError('벡터 차원 정보가 맞지 않아요.')
        for row in archive['data']['plans']:
            record=safe_json(row['data'])
            if not isinstance(record,dict) or not all(k in record for k in ('id','name','date','plan','meta','payload')) or not isinstance(record['plan'],dict) or not isinstance(record['plan'].get('sections'),list) or not 1<=len(record['plan']['sections'])<=10 or not all(isinstance(s,dict) and isinstance(s.get('id'),str) for s in record['plan']['sections']) or not isinstance(record['payload'],dict) or not isinstance(record['meta'],dict):raise ValueError('저장 시간표 형식이 맞지 않아요.')
        for row in archive['data']['evaluation_references']:
            labels=safe_json(row['labels'])
            if not isinstance(labels,dict) or set(labels)!=set(FEATURES) or any(v is not None and v not in ('low','medium','high','missing','unclear','mixed') for v in labels.values()) or row['revision']<1:raise ValueError('평가 검수 기준이 맞지 않아요.')
        for row in archive['data']['evaluation_runs']:
            snapshot=safe_json(row['snapshot']);report=safe_json(row['report'])
            if not isinstance(snapshot,dict) or not isinstance(report,dict) or report.get('schemaVersion')!='ssu-evaluation-report-v1' or not isinstance(snapshot.get('cases'),list) or not 1<=len(snapshot['cases'])<=100:raise ValueError('평가 결과 형식이 맞지 않아요.')
            try:
                predictions=report['predictions'];models={method:report['methods'][method]['model'] for method in ('rules','sbert-hybrid')}
                cases=snapshot['cases'];identifiers={c['id'] for c in cases}
                if len(identifiers)!=len(cases) or snapshot['features']!=FEATURES or set(predictions)!= {'rules','sbert-hybrid'}:raise ValueError('평가 항목이 맞지 않아요.')
                if any(not isinstance(c['id'],str) or not isinstance(c['text'],str) or not 1<=len(c['text'])<=2000 or set(c['labels'])!=set(FEATURES) or any(v is not None and v not in LABELS for v in c['labels'].values()) for c in cases):raise ValueError('평가 원문과 기준을 확인해 주세요.')
                if any(set(values)!=identifiers or any(set(p)!=set(FEATURES) or any(v not in LABELS for v in p.values()) for p in values.values()) for values in predictions.values()):raise ValueError('평가 출력의 항목 연결이 맞지 않아요.')
                if not isinstance(models['sbert-hybrid']['analysisRevision'],str):raise ValueError('평가 모델 버전이 없어요.')
                rebuilt=EvaluationStore.build_report(snapshot,predictions,models)
                # Metrics are recomputed from saved references and outputs, never trusted from a file.
                rebuilt['createdAt']=report['createdAt'];row['report']=dumps(rebuilt)
            except (KeyError,TypeError):raise ValueError('평가 결과의 항목 연결이 맞지 않아요.') from None
        for row in archive['data']['recommendation_receipts']:
            data=safe_json(row['data'])
            if not isinstance(data,dict) or not isinstance(data.get('versions'),dict) or not isinstance(data.get('request'),dict) or not isinstance(data.get('plans'),list) or not 1<=len(data['plans'])<=3:raise ValueError('추천 피드백 원본 형식이 맞지 않아요.')
            if any(not isinstance(p,dict) or not isinstance(p.get('id'),str) or not isinstance(p.get('sections'),list) for p in data['plans']):raise ValueError('피드백 시간표 연결을 확인해 주세요.')
        receipts={r['id']:safe_json(r['data']) for r in archive['data']['recommendation_receipts']}
        for row in archive['data']['recommendation_feedback']:
            data=safe_json(row['data'])
            if not isinstance(data,dict) or set(data)!= {'rating','decision','reasons','comment'} or type(data['rating']) is not int or not 1<=data['rating']<=5 or data['decision'] not in ('chosen','considering','rejected') or not isinstance(data['reasons'],list) or len(data['reasons'])>6 or any(v not in REASONS for v in data['reasons']) or not isinstance(data['comment'],str) or len(data['comment'])>300 or row['revision']<1:raise ValueError('추천 피드백 값이 올바르지 않아요.')
            if row['receipt_id'] not in receipts or row['plan_id'] not in {p['id'] for p in receipts[row['receipt_id']]['plans']}:raise ValueError('추천 피드백 원본이 없어요.')
        for table in ('recommendation_timings','benchmark_runs','catalog_changes'):
            for row in archive['data'][table]:
                if not isinstance(safe_json(row['data']),dict):raise ValueError('측정·변경 기록 형식을 확인해 주세요.')
        for table in ('recommendation_receipts','recommendation_timings','benchmark_runs','catalog_changes'):
            for row in archive['data'][table]:
                try:validate_record(table,safe_json(row['data']))
                except ValueError:raise ValueError('피드백·측정·변경 기록의 형식과 자료 연결을 확인해 주세요.') from None
        return archive

    @staticmethod
    def check_analysis(value):
        if not isinstance(value,dict) or not isinstance(value.get('meta'),dict) or not isinstance(value.get('profiles'),dict) or value['meta'].get('analyzer') not in ('rules','sbert-hybrid') or not value['meta'].get('fingerprint'):raise ValueError('분석 결과 형식이 맞지 않아요.')
        for profile in value['profiles'].values():
            if not isinstance(profile,dict) or not isinstance(profile.get('features'),dict) or set(profile['features'])!=set(FEATURES) or not isinstance(profile.get('featureProfiles'),dict) or set(profile['featureProfiles'])!=set(FEATURES):raise ValueError('분석 항목이 맞지 않아요.')
            if any(v is not None and (type(v) not in (int,float) or not 0<=v<=1) for v in profile['features'].values()):raise ValueError('분석 수준이 올바르지 않아요.')
            for feature,detail in profile['featureProfiles'].items():
                if not isinstance(detail,dict) or detail.get('status') not in ('estimated','missing','unclear','mixed') or detail.get('value')!=profile['features'][feature] or not isinstance(detail.get('evidence'),list):raise ValueError('분석 항목 상세가 맞지 않아요.')
                if type(detail.get('support')) is not int or detail['support']<0 or type(detail.get('coverage')) not in (int,float) or not 0<=detail['coverage']<=1:raise ValueError('분석 근거 수가 맞지 않아요.')
                if any(not isinstance(e,dict) or not isinstance(e.get('reviewId'),str) or not isinstance(e.get('quote'),str) for e in detail['evidence']):raise ValueError('분석 근거 형식이 맞지 않아요.')

    def busy(self,current,db):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='local_analysis_jobs'").fetchone():
            rows=db.execute("SELECT worker FROM local_analysis_jobs WHERE user_id=? AND state IN ('queued','running','committing') AND cancel_requested=0",(current['id'],)).fetchall()
            if any(self.worker is None or r['worker']==self.worker for r in rows):raise BackupConflict('진행 중인 분석을 마치거나 취소한 뒤 복원해 주세요.')

    def apply(self,current,archive,db):
        if current['mode']!=archive['origin']['mode']:raise ValueError('예제 계정과 학교 계정의 백업은 서로 복원할 수 없어요.')
        data=deepcopy(archive['data']);mapping={};compatible=archive['origin']['academicHash']==academic_hash(current['snapshot'])
        for table in MAPPED-{'review_audit_scopes'}:
            for row in data[table]:
                old=row['id'];new=save_hash({'owner':current['id'],'table':table,'id':old})[:64 if table=='recommendation_receipts' else 32]
                column=OWN.get(table)
                exists=db.execute(f'SELECT id FROM {table} WHERE id=? AND {column}=?',(old,current['id'])).fetchone() if column else None
                if exists:new=old
                if table=='review_batches' and old in archive['sharedBatches'] and row['analyzer']=='rules':
                    incoming=safe_json(row['analysis'])
                    incoming_rows=sorted((r['id'],r['section_id'],r['text']) for r in data['reviews'] if r['batch_id']==old)
                    candidates=db.execute("SELECT id,analysis FROM review_batches WHERE owner_id IS NULL AND source='synthetic' AND analyzer='rules' AND fingerprint=?",(row['fingerprint'],)).fetchall()
                    for candidate in candidates:
                        trusted=safe_json(candidate['analysis'])
                        trusted_rows=sorted(tuple(r) for r in db.execute('SELECT id,section_id,text FROM reviews WHERE batch_id=?',(candidate['id'],)))
                        if incoming['profiles']==trusted['profiles'] and incoming_rows==trusted_rows and not any(r['batch_id']==old for t in ('embeddings','local_review_rows') for r in data[t]):new=candidate['id'];break
                if old in mapping and mapping[old]!=new:raise ValueError('충돌하는 백업 식별자예요.')
                mapping[old]=new
        def replace(value):
            if isinstance(value,str):
                if value.startswith('batch:') and value[6:] in mapping:return 'batch:'+mapping[value[6:]]
                return mapping.get(value,value)
            if isinstance(value,list):return [replace(v) for v in value]
            if isinstance(value,dict):return {mapping.get(k,k):replace(v) for k,v in value.items()}
            return value
        # Scoped analyses keep their evidence/IDs but never acquire verified status.
        for table in ORDER:
            if table.startswith('review_audit_'):continue
            for row in data[table]:
                for key,value in list(row.items()):
                    if key in JSON_COLUMNS and value is not None:row[key]=dumps(sanitize(replace(safe_json(value))))
                    elif isinstance(value,str):row[key]=replace(value)
                if table in OWN:row[OWN[table]]=current['id']
                if 'snapshot_hash' in row and compatible and row['snapshot_hash']==archive['origin']['snapshotHash']:row['snapshot_hash']=save_hash(current['snapshot'])
                if table=='personal_policies' and compatible:
                    value=safe_json(row['data'])
                    if value.get('snapshotFingerprint')==archive['origin']['snapshotHash']:value['snapshotFingerprint']=save_hash(current['snapshot'])
                    row['data']=dumps(value)
                if table=='local_school_review_bindings' and compatible:
                    value=safe_json(row['data'])
                    if value.get('snapshot')==archive['origin']['snapshotHash']:value['snapshot']=save_hash(current['snapshot'])
                    row['data']=dumps(value)
                if table=='review_batches':
                    value=safe_json(row['analysis']);value['meta']['batchId']=row['id']
                    if row['source'].startswith('user-provided-'):value['meta']['rightsConfirmed']=False
                    row['analysis']=dumps(value)
                if table=='prepared_analyses':
                    value=safe_json(row['data']);value['meta']['analysisId']=row['id'];row['data']=dumps(value)
                if table=='plans':
                    value=safe_json(row['data']);value['id']=row['id'];row['data']=dumps(value)
                if table=='recommendation_receipts':
                    value=safe_json(row['data']);value['imported']=True;row['data']=dumps(value)
                if table in ('plans','review_batches'):row['request_id']=row['request_hash']=None
        for row in data['review_audit_scopes']:
            old=row['id'];batch=mapping.get(row['batch_id'],row['batch_id']);prepared=mapping.get(row['prepared_id'],row['prepared_id'])
            parent=next((r for r in data['review_batches'] if r['id']==batch),None) if batch else next((r for r in data['prepared_analyses'] if r['id']==prepared),None)
            if not parent:raise ValueError('검수 이력의 원본 분석이 없어요.')
            meta=safe_json(parent['analysis'] if batch else parent['data'])['meta']
            row.update(id=ReviewAuditStore.scope_id(current['id'],meta),owner_id=current['id'],batch_id=batch,prepared_id=prepared,base_version=base_version(meta))
            mapping[old]=row['id']
        for table in ('review_audit_changes','review_audit_history'):
            for row in data[table]:row['scope_id']=mapping.get(row['scope_id'],row['scope_id']);row['data']=dumps(sanitize(replace(safe_json(row['data']))))
        counts={};kept={};skipped=[];skipped_history={}
        existing_scopes={r['id'] for r in data['review_audit_scopes'] if db.execute('SELECT 1 FROM review_audit_scopes WHERE id=? AND owner_id=?',(r['id'],current['id'])).fetchone()}
        # Preserve existing preferences, active school bindings and edited records.
        for table in ORDER:
            counts[table]=kept[table]=0
            for row in data[table]:
                if table in ('review_audit_changes','review_audit_history') and row['scope_id'] in existing_scopes:
                    kept[table]+=1;continue
                columns=list(row);pk=[c['name'] for c in self.columns[table] if c['pk']]
                existing=db.execute(f'SELECT * FROM {table} WHERE '+ ' AND '.join(k+'=?' for k in pk),[row[k] for k in pk]).fetchone()
                if existing:
                    if table=='prepared_catalogs' and safe_json(existing['data'])!=safe_json(row['data']):raise ValueError('기존 개설 자료와 백업 식별자가 충돌해요.')
                    kept[table]+=1;continue
                if table in ('school_candidates','school_confirmations','school_academic_limits','personal_policies','school_review_bindings','local_school_review_bindings') and not compatible:
                    skipped.append(table);continue
                history_limits={'recommendation_timings':100,'benchmark_runs':10,'catalog_changes':10}
                if table in history_limits and db.execute(f'SELECT count(*) FROM {table} WHERE user_id=?',(current['id'],)).fetchone()[0]>=history_limits[table]:
                    skipped_history[table]=skipped_history.get(table,0)+1;continue
                if table=='evaluation_runs':
                    snapshot=safe_json(row['snapshot']);report=safe_json(row['report'])
                    revision=report.get('methods',{}).get('sbert-hybrid',{}).get('model',{}).get('analysisRevision')
                    row['signature']=EvaluationStore.signature(snapshot,revision)
                    if db.execute('SELECT 1 FROM evaluation_runs WHERE user_id=? AND signature=?',(current['id'],row['signature'])).fetchone():kept[table]+=1;continue
                db.execute(f'INSERT INTO {table} ('+','.join(columns)+') VALUES ('+','.join('?' for _ in columns)+')',[row[k] for k in columns]);counts[table]+=1
        for table,column,limit in [('plans','user_id',20),('review_batches','owner_id',20),('evaluation_runs','user_id',20)]:
            if db.execute(f'SELECT count(*) FROM {table} WHERE {column}=?',(current['id'],)).fetchone()[0]>limit:raise ValueError('보관 한도를 넘어요. 기존 자료를 정리한 뒤 복원해 주세요.')
        for table,limit in [('recommendation_feedback',100),('recommendation_receipts',200),('recommendation_timings',100),('benchmark_runs',10),('catalog_changes',10)]:
            if db.execute(f'SELECT count(*) FROM {table} WHERE user_id=?',(current['id'],)).fetchone()[0]>limit:raise ValueError('피드백·변경 이력 보관 한도를 넘어요. 기존 자료를 정리해 주세요.')
        for table,limit in [('prepared_catalogs',20),('prepared_analyses',40)]:
            if db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]>limit:raise ValueError('개설·분석 자료 보관 한도를 넘어요.')
        if db.execute('PRAGMA foreign_key_check').fetchone():raise ValueError('백업의 자료 연결이 올바르지 않아요.')
        return {'added':counts,'kept':kept,'academicContextMatches':compatible,'skippedAcademicData':sorted(set(skipped)),'skippedHistoryData':skipped_history,
            'message':'기존 자료를 유지하고 없는 자료를 추가합니다. 로그인 세션·학교 비밀번호·모델 파일은 복원하지 않습니다.'}

    def preview(self,current,archive):
        archive=deepcopy(archive)
        self.validate(archive)
        if current['mode']=='sample' and archive['sharedBatches']:
            from .reviews import analyze_reviews
            from .sample_reviews import sample_reviews
            baseline=analyze_reviews(sample_reviews(),self.store.catalog())
            if not self.store.find_sample_batch('rules',baseline['meta']['fingerprint']):self.store.save_batch(sample_reviews(),baseline)
        with self.store.connection(write=True) as db:
            self.busy(current,db);base=self.state_digest(current,db)
            db.execute('SAVEPOINT backup_check')
            try:summary=self.apply(current,archive,db)
            except sqlite3.IntegrityError:raise ValueError('백업의 자료 연결 또는 식별자가 올바르지 않아요.') from None
            finally:db.execute('ROLLBACK TO backup_check');db.execute('RELEASE backup_check')
            token=secrets.token_hex(24)
            db.execute('DELETE FROM backup_previews WHERE user_id=? OR expires<?',(current['id'],time.time()))
            db.execute('INSERT INTO backup_previews VALUES (?,?,?,?,?,?,?)',(token,current['id'],dumps(archive),base,dumps(summary),None,time.time()+900))
        return {'token':token,'summary':summary,'expiresInSeconds':900,'fileChecksum':archive['checksum']}

    def commit(self,current,token):
        with self.store.connection(write=True) as db:
            row=db.execute('SELECT * FROM backup_previews WHERE token=? AND user_id=?',(token,current['id'])).fetchone()
            if not row or row['expires']<time.time():raise BackupConflict('복원 미리보기가 만료됐어요. 파일을 다시 확인해 주세요.')
            if row['result']:return json.loads(row['result'])
            self.busy(current,db)
            if row['base_digest']!=self.state_digest(current,db):raise BackupConflict('미리보기 후 현재 자료가 바뀌었어요. 다시 미리보기를 확인해 주세요.')
            summary=self.apply(current,json.loads(row['archive']),db)
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='local_analysis_jobs'").fetchone():
                db.execute("UPDATE local_analysis_jobs SET cancel_requested=1 WHERE user_id=? AND state IN ('queued','running','committing')",(current['id'],))
            result={'ok':True,'summary':summary,'message':'복원했어요. 현재 화면을 다시 열어 연결 상태를 확인해 주세요.'}
            db.execute('UPDATE backup_previews SET archive=NULL,result=? WHERE token=?',(dumps(result),token))
        return result
