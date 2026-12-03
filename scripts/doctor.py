"""Read-only local setup diagnosis. Does not download models or create/reset a DB."""
import argparse
import errno
from contextlib import closing
from hashlib import sha256
import importlib.metadata
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from backend.app.review_embeddings import embedding_status, model_directory, read_manifest
from backend.app.app_meta import BUILD_ID, PROJECT_ID


def model_digest(directory):
    digest=sha256()
    for file in sorted(directory.rglob('*')):
        if file.is_file() and file.name!='model-fingerprint.json' and '.cache' not in file.parts:
            digest.update(file.relative_to(directory).as_posix().encode())
            with file.open('rb') as stream:
                for chunk in iter(lambda:stream.read(1024*1024),b''):
                    digest.update(chunk)
    return digest.hexdigest()


def dependencies():
    results={}
    for name in ('fastapi','uvicorn','httpx','ortools','sentence-transformers','torch','sqlite-vec'):
        try: results[name]=importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError: results[name]=None
    return results


def database_status(path):
    if not path.exists():
        return {'exists':False,'ok':True,'message':'첫 실행 시 예제 DB를 생성합니다.'}
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=2)) as db:
            check=db.execute('PRAGMA quick_check').fetchone()[0]
        return {'exists':True,'ok':check=='ok','message':'SQLite 파일 검사 정상' if check=='ok' else 'DB 무결성 확인 필요'}
    except (OSError,sqlite3.Error):
        return {'exists':True,'ok':False,'message':'DB를 읽지 못했습니다. 자동 삭제·초기화하지 않습니다.'}


def port_in_use(port=8765):
    try:
        with socket.socket() as sock:
            sock.settimeout(.2)
            result=sock.connect_ex(('127.0.0.1',port))
        return True if result==0 else False if result in (errno.ECONNREFUSED,10061) else None
    except OSError:
        return None


def server_identity(port=8765):
    """Read only the public health identity; no cookies, proxies or redirects."""
    try:
        import httpx
    except ImportError:
        return {'state':'unavailable','currentBuild':False}
    try:
        response=httpx.get(f'http://127.0.0.1:{port}/api/health',timeout=1,trust_env=False,follow_redirects=False)
        if response.status_code!=200 or len(response.content)>65536:
            return {'state':'unrecognized','currentBuild':False}
        value=response.json()
        current=isinstance(value,dict) and value.get('build')==BUILD_ID and value.get('project')==PROJECT_ID
        return {'state':'current' if current else 'other-build','currentBuild':current}
    except (httpx.HTTPError, ValueError, OSError):
        return {'state':'unavailable','currentBuild':False}


def diagnose(*,verify_model=False,check_port=True,port=8765):
    packages=dependencies()
    base_ok=sys.version_info>=(3,10) and all(packages[n] for n in ('fastapi','uvicorn','httpx'))
    db=database_status(Path(os.environ.get('SSU_DATABASE_PATH',ROOT/'data/private/ssu-time.sqlite3')))
    model=embedding_status()
    if verify_model:
        manifest,error=read_manifest()
        model['integrityVerified']=bool(manifest and not error and model_digest(model_directory())==manifest['sha256'])
        if not model['integrityVerified']:
            model['integrityMessage']='파일 지문 불일치 또는 유효한 지문 없음. 자동 다운로드·수정하지 않았습니다.'
    busy=port_in_use(port) if check_port else None
    server=server_identity(port) if busy else None
    warnings=[]
    if not model['ready']:warnings.append('SBERT는 준비되지 않았습니다. 규칙 방식으로 시연 가능합니다.')
    if model['ready'] and not model.get('analysisReady',True):
        warnings.append('임베딩은 준비됐지만 원문 주장 판정 NLI 모델이 미준비입니다. full 설치 또는 download_grounding.py --download 후 재시작하세요.')
    if not packages.get('ortools'):warnings.append('OR-Tools 미설치: 기존 DFS로 대체됩니다. requirements-solver.txt를 설치하세요.')
    if busy and server['currentBuild']:warnings.append(f'{port} 포트에서 현재 팀 공유본 실행을 확인했습니다.')
    if busy and not server['currentBuild']:warnings.append(f'{port} 포트가 사용 중이지만 현재 팀 공유본 빌드는 확인되지 않았습니다. 실행 폴더를 확인하거나 다른 포트를 사용하세요. 자동 종료하지 않습니다.')
    if check_port and busy is None:warnings.append('로컬 포트 접근 결과를 확인하지 못했습니다. 포트가 비어 있다고 확정하지 않습니다.')
    if verify_model and not model['integrityVerified']:warnings.append(model['integrityMessage'])
    return {'ok':bool(base_ok and db['ok'] and (not verify_model or model['integrityVerified'])),'python':sys.version.split()[0],'packages':packages,
            'database':db,'embedding':model,'portInUse':busy,'server':server,'expectedBuild':BUILD_ID,'warnings':warnings,
            'scope':'로컬 설치·파일 검사만 수행. 학교 인증/강의평 정확도 검증 아님.'}


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--json',action='store_true');parser.add_argument('--verify-model',action='store_true')
    parser.add_argument('--port',type=int,default=8765)
    args=parser.parse_args()
    if not 1024<=args.port<=65535:parser.error('port must be 1024..65535')
    result=diagnose(verify_model=args.verify_model,port=args.port)
    if args.json:print(json.dumps(result,ensure_ascii=False,indent=2))
    else:
        print('SSU-Time 로컬 환경 진단 / Python',result['python'])
        for name,version in result['packages'].items():print(f'  {name}: {version or "미설치"}')
        print('DB:',result['database']['message'])
        print('SBERT:', '실행 준비됨 (로딩은 별도)' if result['embedding']['ready'] else '미준비')
        if args.verify_model:print('모델 파일 지문:', '일치' if result['embedding']['integrityVerified'] else '확인 필요')
        for warning in result['warnings']:print('주의:',warning)
        print('학교 인증과 실제 강의 데이터는 별도 검증이 필요합니다.')
        print('진단 결과:', '정상' if result['ok'] else '확인 필요 - README 설치 안내를 확인하세요.')
    return 0 if result['ok'] else 1


if __name__=='__main__':raise SystemExit(main())
