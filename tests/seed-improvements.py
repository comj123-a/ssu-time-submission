"""Seed a dedicated UI-test DB with fictional school records, never a school request."""
import argparse
from pathlib import Path
import json
import sys
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from backend.app.storage import Store
from backend.app.school_catalog import SchoolStore
from tests.test_school_catalog import fixture,SNAPSHOT


def seed(path):
    path=path.resolve()
    if not path.is_relative_to(ROOT/'artifacts') or not path.name.startswith('improvements-ui-') or path.suffix!='.sqlite3':raise ValueError('use artifacts/improvements-ui-*.sqlite3 only')
    store=Store(path);token,_=store.create_session('usaint',SNAPSHOT);current=store.session(token);school=SchoolStore(store)
    options={'college':'가상 대학','department':'가상 학과','majors':['가상 전공'],'optional':[],'required':[],'year':2026,'semester':'2'}
    with patch('backend.app.school_catalog.fetch_options',return_value=options),patch('backend.app.school_catalog.fetch_scope',return_value=fixture()) as fetch:
        old=school.load(current,2026,'2','major',None);section=old['courses'][0]['sections'][0]
        store.save_plan(current['id'],'이전 가상 시간표',{'credits':3,'sections':[{'id':section['id'],'courseName':'가상 과목'}]},{'sample':False,'dataVersion':old['version']},{'courseIds':[]})
        changed=fixture();changed['items'][0]['professor']='새 교수 <img src=x onerror=alert(1)>';changed['items'][0]['scheduleText']='월 10:30-11:45 (가상 강의실)';fetch.return_value=changed
        new=school.refresh_loaded(current)
    (ROOT/'artifacts/improvements-school-session.json').write_text(json.dumps({'token':token,'changeId':new['changeSummary']['id']}),encoding='utf8')
    print('Seeded fictional school account and exact catalog change; no school calls.')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--db',type=Path,default=ROOT/'artifacts/improvements-ui-v34.sqlite3');args=parser.parse_args();seed(args.db)
