"""Inspect staged file paths/content only; never scans the user's private DB or credentials."""
from pathlib import Path
import re
import subprocess
import sys
ROOT=Path(__file__).resolve().parents[1]


def forbidden_path(name):
    path=Path(name)
    blocked={'models','node_modules','.venv','.deps','.tools','artifacts','tmp','output','dist','__pycache__','usaint-adapter'}
    return (any(p in blocked for p in path.parts) or 'private' in path.parts or 'imports' in path.parts
        or path.name.startswith('.env') or re.search(r'\.(?:sqlite\w*|db|pptx|pdf|zip|pyc)$',name,re.I)
        or (name.startswith('frontend/') and not name.startswith('frontend/journey/')
            and name != 'frontend/theme/ssu-minty.scss'))


def main():
    names=subprocess.run(['git','ls-files','-z'],cwd=ROOT,check=True,capture_output=True).stdout.decode().split('\0')
    findings=[]
    tokens=re.compile(rb'gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[A-Z0-9]{16}|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----')
    for name in filter(None,names):
        if forbidden_path(name):
            findings.append((name,'forbidden shared path'));continue
        value=subprocess.run(['git','show',':'+name],cwd=ROOT,check=True,capture_output=True).stdout
        if tokens.search(value):findings.append((name,'possible credential; not printed'))
        if re.search(rb'[A-Za-z]:[\\/]Users[\\/][^\\/"\s]+',value):findings.append((name,'personal absolute path'))
    for name,kind in findings:print(f'{name}: {kind}')
    print(f'Staged sharing audit: {len(list(filter(None,names)))} files; {len(findings)} findings. Pattern scan is not a security certification.')
    return int(bool(findings))
if __name__=='__main__':raise SystemExit(main())
