"""Validate a local catalog file without importing to DB or making network requests."""
import argparse
import json
from pathlib import Path
import sys
from pydantic import ValidationError

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from backend.app.data_contracts import parse_catalog, preview


def main():
    parser=argparse.ArgumentParser();parser.add_argument('path');args=parser.parse_args()
    path=Path(args.path)
    try:
        if path.stat().st_size>2_000_000:raise ValueError('oversized')
        result=preview(parse_catalog(path.read_bytes()))
    except (OSError,ValueError,ValidationError):
        # Do not echo arbitrary input fields that may include private data.
        print(json.dumps({'ok':False,'message':'파일 크기·JSON·규격·중복 ID·시간·출처 권한을 확인하세요. 입력 원문을 출력하지 않습니다.'},ensure_ascii=False))
        return 1
    print(json.dumps({'ok':True,**result},ensure_ascii=False,indent=2))
    return 0


if __name__=='__main__':raise SystemExit(main())
