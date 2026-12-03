"""Inspect exactly the staged/tracked Git files; never print secret contents."""
import json
from pathlib import Path
import re
import subprocess

ROOT=Path(__file__).resolve().parents[1]
PRIVATE_DIRS={'.venv','.deps','.ml-deps','.tools','models','artifacts','tmp','output','node_modules','__pycache__'}
SECRET_PATTERNS=[re.compile(rb'gh[pousr]_[A-Za-z0-9]{36,}'),
                 re.compile(rb'github_pat_[A-Za-z0-9_]{40,}'),
                 re.compile(rb'sk-[A-Za-z0-9_-]{32,}'),
                 re.compile(rb'AKIA[A-Z0-9]{16}'),
                 re.compile(rb'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----')]


def inspect_file(name, data):
    path=Path(name)
    issues=[]
    parts=set(path.parts)
    if parts & PRIVATE_DIRS or ('data' in parts and parts & {'private','imports'}):
        issues.append('private-or-generated-path')
    if path.name.startswith('.env') and path.name!='.env.example':
        issues.append('environment-file')
    if path.suffix.lower() in {'.db','.sqlite','.sqlite3','.safetensors','.pt','.pth','.pkl','.log'}:
        issues.append('database-model-or-log')
    if len(data)>2_000_000:
        issues.append('unexpected-large-file')
    if any(pattern.search(data) for pattern in SECRET_PATTERNS):
        issues.append('credential-pattern')
    return issues


def check():
    names=subprocess.check_output(['git','ls-files','--cached','-z'],cwd=ROOT).decode('utf-8').split('\0')
    results=[]
    count=0
    for name in filter(None,names):
        # Read the index blob, not the working file: this is what a commit sends.
        data=subprocess.check_output(['git','show',':'+name],cwd=ROOT)
        count+=1
        issues=inspect_file(name,data)
        if issues:results.append({'file':name,'issues':issues})
    return {'ok':not results,'indexedFiles':count,'findings':results,
            'scope':'Known path/size/credential patterns in Git index only; not a security certification or full personal-data detector.'}


if __name__=='__main__':
    result=check()
    print(json.dumps(result,ensure_ascii=False,indent=2))
    raise SystemExit(0 if result['ok'] else 1)
