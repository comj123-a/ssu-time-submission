"""Owned local analysis jobs. Cooperative cancellation and persistent checkpoints."""
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import json
import secrets
from threading import Lock
import time
from .storage import dumps,save_hash


class JobCancelled(Exception):pass


class ReviewJobs:
    def __init__(self,store):
        self.store=store;self.token=secrets.token_hex(16)
        self.pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='local-review')
        self.lock=Lock();self.futures={}
        with store.connection(write=True) as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS local_analysis_jobs(
                    id TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    worker TEXT NOT NULL,state TEXT NOT NULL,cancel_requested INTEGER NOT NULL DEFAULT 0,
                    payload TEXT NOT NULL,progress TEXT NOT NULL,result TEXT,updated_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS local_analysis_work(
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    key TEXT NOT NULL,data TEXT NOT NULL,updated_at REAL NOT NULL,
                    PRIMARY KEY(user_id,key));
            ''')

    def view(self,owner,identifier=None,*,kind=None):
        with self.store.connection() as db:
            clauses=['user_id=?'];values=[owner]
            if identifier:clauses.append('id=?');values.append(identifier)
            if kind:clauses.append("COALESCE(json_extract(payload,'$.jobKind'),'school-reviews')=?");values.append(kind)
            row=db.execute('SELECT * FROM local_analysis_jobs WHERE '+' AND '.join(clauses)+' ORDER BY rowid DESC LIMIT 1',values).fetchone()
        if not row:return None
        state=row['state']
        if row['worker']!=self.token and state in ('queued','running','committing'):state='interrupted'
        progress=json.loads(row['progress'])
        if state=='interrupted':progress['phase']='서버 재시작으로 분석 중단됨'
        return {'id':row['id'],'state':state,'cancelRequested':bool(row['cancel_requested']),
            **progress,'result':json.loads(row['result']) if row['result'] else None}

    def start(self,current,payload,perform):
        with self.lock:
            self.futures={key:value for key,value in self.futures.items() if not value.done()}
            identifier=self._enqueue(current,payload)
            self.futures[identifier]=self.pool.submit(self._run,current,identifier,payload,perform)
            return self.view(current['id'],identifier)

    def _enqueue(self,current,payload):
        with self.store.connection(write=True) as db:
            active=db.execute("SELECT id,worker FROM local_analysis_jobs WHERE user_id=? AND state IN ('queued','running','committing') AND cancel_requested=0",(current['id'],)).fetchone()
            if active and active['worker']==self.token:raise ValueError('이미 진행 중인 분석이 있어요.')
            # An explicitly restarted job supersedes an abandoned worker. Its next checkpoint cannot publish.
            if active:db.execute('UPDATE local_analysis_jobs SET cancel_requested=1 WHERE id=?',(active['id'],))
            if db.execute("SELECT count(*) FROM local_analysis_jobs WHERE worker=? AND state IN ('queued','running','committing')",(self.token,)).fetchone()[0]>=4:
                raise ValueError('분석 대기열이 가득 찼어요. 잠시 후 다시 시도해 주세요.')
            identifier=secrets.token_hex(16)
            db.execute('INSERT INTO local_analysis_jobs VALUES (?,?,?,?,?,?,?,?,?)',
                (identifier,current['id'],self.token,'queued',0,dumps(payload),dumps({'phase':'대기 중','completed':0,'total':None}),None,time.time()))
            db.execute("DELETE FROM local_analysis_jobs WHERE user_id=? AND state IN ('completed','cancelled','failed','interrupted') AND id NOT IN (SELECT id FROM local_analysis_jobs WHERE user_id=? ORDER BY rowid DESC LIMIT 20)",(current['id'],current['id']))
        return identifier

    def _run(self,current,identifier,payload,perform):
        task=JobTask(self,current['id'],identifier)
        try:
            with self.store.connection(write=True) as db:
                # A queued cancellation and worker startup must have one winner.
                task.check(db)
                db.execute("UPDATE local_analysis_jobs SET state='running' WHERE id=?",(identifier,))
            result=perform(current,payload,task)
            task.finish('completed',result)
        except JobCancelled:task.finish('cancelled',{'message':'취소했어요. 완료한 분석은 재시도할 때 재사용합니다.'})
        except Exception:
            # No raw review text, paths, native errors, or secrets in the public status.
            message={'evaluation':'품질 평가를 완료하지 못했어요. 로컬 모델과 평가 자료를 확인하고 재시도해 주세요.',
                'benchmark':'성능 검사를 완료하지 못했어요. 설치된 추천 엔진과 검증 자료를 확인한 뒤 다시 실행해 주세요.'}.get(payload.get('jobKind'),
                '분석을 완료하지 못했어요. 현재 과목 목록·기존 원문·로컬 모델을 확인하고 다시 시도해 주세요. 이전 연결은 유지됩니다.')
            task.finish('failed',{'message':message})

    def cancel(self,owner,identifier):
        with self.store.connection(write=True) as db:
            row=db.execute('SELECT state FROM local_analysis_jobs WHERE id=? AND user_id=?',(identifier,owner)).fetchone()
            if not row:raise ValueError('작업을 찾지 못했어요.')
            if row['state']=='committing':raise ValueError('결과를 저장 중이에요. 완료 후 연결을 해제할 수 있어요.')
            if row['state'] in ('queued','running'):db.execute('UPDATE local_analysis_jobs SET cancel_requested=1 WHERE id=?',(identifier,))
            if row['state']=='queued':
                JobTask(self,owner,identifier).finish('cancelled',{'message':'대기 중인 분석을 취소했어요. 완료한 항목은 재시도할 때 재사용합니다.'},db=db)
        if row['state']=='queued':
            with self.lock:
                future=self.futures.get(identifier)
                if future:future.cancel()
        return self.view(owner,identifier)

    def retry(self,current,identifier,perform):
        with self.store.connection() as db:
            row=db.execute('SELECT payload,state,worker FROM local_analysis_jobs WHERE id=? AND user_id=?',(identifier,current['id'])).fetchone()
        if not row or row['state']=='completed' or row['worker']==self.token and row['state'] in ('queued','running','committing'):
            raise ValueError('종료되거나 중단된 작업만 재시도할 수 있어요.')
        return self.start(current,json.loads(row['payload']),perform)


class JobTask:
    def __init__(self,jobs,owner,identifier):self.jobs=jobs;self.owner=owner;self.id=identifier
    def check(self,db=None):
        if db is None:
            with self.jobs.store.connection() as connection:return self.check(connection)
        row=db.execute('SELECT cancel_requested FROM local_analysis_jobs WHERE id=? AND user_id=?',(self.id,self.owner)).fetchone()
        if not row or row['cancel_requested']:raise JobCancelled()
    def progress(self,phase,completed=0,total=None):
        self.check()
        with self.jobs.store.connection(write=True) as db:
            db.execute('UPDATE local_analysis_jobs SET progress=?,updated_at=? WHERE id=?',
                (dumps({'phase':phase,'completed':completed,'total':total}),time.time(),self.id))
    def committing(self):
        with self.jobs.store.connection(write=True) as db:
            self.check(db)
            db.execute("UPDATE local_analysis_jobs SET state='committing',progress=?,updated_at=? WHERE id=?",
                (dumps({'phase':'분석 결과 연결 중','completed':0,'total':None}),time.time(),self.id))
    def finish(self,state,result,*,db=None):
        if db is None:
            with self.jobs.store.connection(write=True) as connection:
                return self.finish(state,result,db=connection)
        phase={'completed':'분석·연결 완료','cancelled':'분석 취소됨','failed':'분석 실패'}.get(state,state)
        db.execute('UPDATE local_analysis_jobs SET state=?,progress=?,result=?,updated_at=? WHERE id=?',
            (state,dumps({'phase':phase,'completed':0,'total':None}),dumps(result),time.time(),self.id))


class WorkCache:
    def __init__(self,store,owner,revision,check):
        self.store=store;self.owner=owner;self.revision=revision;self.check=check;self.hits=0
        with store.connection(write=True) as db:
            db.execute('''CREATE TABLE IF NOT EXISTS local_analysis_work(
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                key TEXT NOT NULL,data TEXT NOT NULL,updated_at REAL NOT NULL,PRIMARY KEY(user_id,key))''')
    def key(self,text,feature):return save_hash({'text':text,'feature':feature,'revision':self.revision})
    def read(self,text,feature):
        self.check()
        with self.store.connection() as db:
            row=db.execute('SELECT data FROM local_analysis_work WHERE user_id=? AND key=?',(self.owner,self.key(text,feature))).fetchone()
        if row:self.hits+=1
        return json.loads(row['data']) if row else None
    def write(self,text,feature,value):
        self.check()
        with self.store.connection(write=True) as db:
            db.execute('INSERT INTO local_analysis_work VALUES (?,?,?,?) ON CONFLICT(user_id,key) DO UPDATE SET data=excluded.data,updated_at=excluded.updated_at',
                (self.owner,self.key(text,feature),dumps(value),time.time()))
            db.execute('DELETE FROM local_analysis_work WHERE user_id=? AND key NOT IN (SELECT key FROM local_analysis_work WHERE user_id=? ORDER BY updated_at DESC LIMIT 5000)',(self.owner,self.owner))


@lru_cache(maxsize=4)
def jobs_for_path(path):
    from .storage import Store
    return ReviewJobs(Store(path))
