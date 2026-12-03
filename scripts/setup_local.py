"""Explicit local installer. No school auth, private data copy, hosting or deletion.

Run using Python3.12. basic installs rules+CP; full additionally installs native
school support, CPU ML/vector packages and public models inside this checkout.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import venv

ROOT = Path(__file__).resolve().parents[1]
MODELS = ('paraphrase-multilingual-MiniLM-L12-v2', 'mmarco-mMiniLMv2-L12-H384-v1', 'review-grounding-mdeberta-v3')


def local_environment(root=ROOT):
    environment = os.environ.copy()
    # Do not leak an old shell's external interpreter/model overrides into setup.
    for name in ('PYTHONPATH', 'PYTHONHOME', 'SSU_DATABASE_PATH', 'SSU_USAINT_ADAPTER_URL'):
        environment.pop(name, None)
    environment.update(PYTHONUTF8='1', SSU_ENABLE_USAINT='0',
        SSU_SYNTHETIC_REVIEW_DEMO='0', SSU_REVIEW_RERANKER='auto',
        SSU_EMBEDDING_MODEL_PATH=str(root/'models'/MODELS[0]),
        SSU_RERANKER_MODEL_PATH=str(root/'models'/MODELS[1]),
        SSU_GROUNDING_MODEL_PATH=str(root/'models'/MODELS[2]))
    return environment


def prepared_model(root, name):
    folder = root/'models'/name
    return all((folder/part).is_file() for part in ('config.json', 'model.safetensors', 'model-fingerprint.json'))


def install_steps(mode, root=ROOT):
    if mode not in ('basic', 'full'):
        raise ValueError('unsupported setup mode')
    # Avoid eagerly compiling thousands of ML modules during Windows setup.
    # Python still creates bytecode on demand when those modules are imported.
    steps = [['-m', 'pip', 'install', '--no-compile', '-r', 'requirements-full.txt' if mode=='full' else 'requirements.txt'],
             ['-m', 'pip', 'check'], ['scripts/check_team_setup.py']]
    if mode == 'full':
        if not prepared_model(root, MODELS[0]):
            steps.append(['scripts/download_model.py', '--download'])
        if not prepared_model(root, MODELS[1]):
            steps.append(['scripts/download_reranker.py', '--download'])
        if not prepared_model(root, MODELS[2]):
            steps.append(['scripts/download_grounding.py', '--download'])
        steps.append(['scripts/check_local_runtime.py', '--full'])
    return steps


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('basic','full'), default='basic')
    parser.add_argument('--plan-only', action='store_true', help='Print intended steps only. Never install/download or create a DB.')
    args=parser.parse_args()
    python=ROOT/'.venv'/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
    steps=install_steps(args.mode)
    if args.plan_only:
        print(json.dumps({'mode':args.mode,'venv':'.venv','steps':steps,
            'schoolLoginUsed':False,'databaseReset':False},ensure_ascii=False,indent=2))
        return 0
    if sys.version_info[:2] != (3,12):
        raise SystemExit('Install Python 3.12 x64 first; then run setup.cmd or py -3.12 scripts/setup_local.py.')
    environment=local_environment()
    if not python.is_file():
        print('Creating this checkout\'s .venv (no system-site-packages).',flush=True)
        venv.EnvBuilder(with_pip=True,clear=False,system_site_packages=False).create(ROOT/'.venv')
    verify='import sys; from pathlib import Path; assert sys.version_info[:2]==(3,12); assert Path(sys.prefix).resolve()==Path(sys.argv[1]).resolve()'
    subprocess.run([str(python),'-c',verify,str(ROOT/'.venv')],cwd=ROOT,env=environment,check=True)
    for step in steps:
        print('Running:', ' '.join(step),flush=True)
        subprocess.run([str(python),*step],cwd=ROOT,env=environment,check=True)
    print('Setup complete. Use start.cmd (demo) or start-usaint.cmd (your own school login).',flush=True)
    return 0


if __name__=='__main__':
    try:
        raise SystemExit(main())
    except subprocess.CalledProcessError:
        raise SystemExit('A setup step failed. Existing files/DB were not reset. See docs/LOCAL_SETUP.md.') from None
