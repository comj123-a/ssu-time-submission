"""One-command team checks with synthetic data; no new reviews or model setup."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from time import monotonic

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def steps(full=False, frontend=False):
    result=([('python-regressions',[sys.executable,'-m','unittest','discover','-s','tests','-p','test_*.py','-q'])]
        if full else [
            ('team-setup',[sys.executable,'scripts/check_team_setup.py']),
            ('preference-matrix',[sys.executable,'scripts/check_recommendation_preferences.py']),
            ('review-audit-and-score',[sys.executable,'-m','unittest','tests.test_review_audit','tests.test_score_breakdown','tests.test_taste_comparison','tests.test_local_review_jobs','tests.test_improvements','tests.test_data_tools','-q'])])
    if frontend:
        node=shutil.which('node') or 'node'
        result += [('frontend-unit',[node,'--run','test:unit']),
                   ('frontend-format',[node,'node_modules/prettier/bin/prettier.cjs','--check','frontend','tests/*.mjs','package.json'])]
    result += [('diff-whitespace',['git','diff','--check'])]
    return result


def environment(folder):
    env={k:v for k,v in os.environ.items() if not k.startswith('SSU_') and k not in (
        'GEMINI_API_KEY','OPENAI_API_KEY','HF_TOKEN','PYTHONPATH','PYTHONHOME')}
    temp=folder/'temp';temp.mkdir(parents=True,exist_ok=True)
    env.update(PYTHONUTF8='1',HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',
        SSU_ENABLE_USAINT='0',SSU_ALLOW_EXTERNAL_REVIEW_ANALYSIS='0',SSU_REVIEW_LLM_PROVIDER='local',
        SSU_REVIEW_SEMANTIC_ENGINE='nli-legacy',SSU_RUN_MODEL_TESTS='0',
        SSU_PRIVATE_REVIEW_PILOT='0',SSU_SYNTHETIC_REVIEW_DEMO='0',
        SSU_DATABASE_PATH=str(folder/'synthetic-runtime.sqlite3'),TEMP=str(temp),TMP=str(temp))
    return env


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--full',action='store_true',help='all Python regressions instead of the quick checks')
    p.add_argument('--frontend',action='store_true',help='also run installed Node tests/format check; never installs packages')
    p.add_argument('--plan-only',action='store_true')
    args=p.parse_args()
    planned=steps(args.full,args.frontend)
    if args.plan_only:
        print(json.dumps({'steps':[name for name,_ in planned],'newReviewsRequired':False,
            'schoolLoginUsed':False,'modelDownloadUsed':False,'externalModelCalls':False},indent=2))
        return 0
    folder=ROOT/'artifacts/development-check';folder.mkdir(parents=True,exist_ok=True)
    env=environment(folder)
    report={'ok':True,'checks':[],'newReviewsRequired':False,'schoolLoginUsed':False,
        'externalModelCalls':False,'realReviewAccuracyVerified':False}
    from backend.app.app_meta import BUILD_ID
    report['build']=BUILD_ID
    for name,command in planned:
        started=monotonic();log=folder/(name+'.log')
        print('Checking '+name+' ...',flush=True)
        try:
            with log.open('w',encoding='utf8') as out:
                result=subprocess.run(command,cwd=ROOT,env=env,stdout=out,stderr=subprocess.STDOUT,timeout=1200)
            code=result.returncode
        except (OSError,subprocess.TimeoutExpired):
            code=-1
        report['checks'].append({'name':name,'ok':code==0,'exitCode':code,
            'seconds':round(monotonic()-started,3),'log':log.relative_to(ROOT).as_posix()})
        report['ok'] &= code==0
        print(name+(': passed' if code==0 else ': FAILED (see '+log.relative_to(ROOT).as_posix()+')'),flush=True)
    target=folder/'report.json'
    target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print('Report: '+target.relative_to(ROOT).as_posix(),flush=True)
    return 0 if report['ok'] else 1


if __name__=='__main__':raise SystemExit(main())
