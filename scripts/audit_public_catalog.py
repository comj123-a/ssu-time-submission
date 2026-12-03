"""Offline, read-only public-offering audit. Never reads identities, grades or cookies."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sqlite3
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from backend.app.course_lookup import credits_from_text
from backend.app.school_catalog import normalize_catalog, school_schedule
from backend.app.schedule_window import START_MINUTE, END_MINUTE


def audit(data):
    rows={}; conflicts=0; limited=False; credit_mismatches=0
    for block in data.get('scopes',{}).values():
        limited |= bool(block.get('meta',{}).get('limited'))
        for row in block.get('items',[]):
            if row['id'] in rows and row != rows[row['id']]: conflicts+=1
            rows[row['id']]=row
    for row in rows.values():
        if credits_from_text(row.get('timePointsText')) != row.get('credits'): credit_mismatches+=1
    courses, excluded=normalize_catalog(list(rows.values()),data['term'])
    groups=Counter(c['code'] for c in courses)
    buckets=Counter();roundtrip=0
    for c in courses:
        for s in c['sections']:
            if not s['meetings']:buckets['unknownSchedule']+=1;continue
            if any(m['day']>4 for m in s['meetings']):buckets['weekend']+=1;continue
            if any(m['start']<START_MINUTE or m['end']>END_MINUTE for m in s['meetings']):buckets['outsideWindow']+=1;continue
            buckets['weekdaySupported']+=1
            if any(m['end']>1080 for m in s['meetings']):buckets['eveningSupported']+=1
            if school_schedule(s['scheduleText']) != s['meetings']:roundtrip+=1
    accounted=len(excluded)+sum(len(c['sections']) for c in courses)
    return {'ok':not(conflicts or credit_mismatches or roundtrip or any(n>1 for n in groups.values()) or accounted!=len(rows)),
        'term':data['term'],'rawRows':len(rows),'courses':len(courses),
        'normalizedSections':sum(len(c['sections']) for c in courses),'excludedRows':len(excluded),
        'exclusionReasons':dict(Counter(r['reason'] for r in excluded)),
        'conflictingIdentities':conflicts,'conflictingSubjectCodes':sum(n>1 for n in groups.values()),
        'creditFieldMismatches':credit_mismatches,'scheduleRoundtripMismatches':roundtrip,
        'rowsAccountedFor':accounted==len(rows),'retrievalLimited':limited,**dict(buckets),
        'scope':'Cached public rows only; complete school coverage and personal eligibility NOT verified.'}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--database',required=True);args=p.parse_args()
    try:
        path=Path(args.database).resolve()
        with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True) as db:
            # Deliberately do NOT select user_id, snapshot_hash or join any academic table.
            values=[json.loads(r[0]) for r in db.execute('SELECT data FROM school_candidates')]
        reports=[audit(v) for v in values]
        print(json.dumps({'ok':bool(reports) and all(r['ok'] for r in reports),'cachedCatalogs':reports,
            'networkUsed':False,'databaseChanged':False},ensure_ascii=False,indent=2))
        return 0 if reports and all(r['ok'] for r in reports) else 1
    except Exception:
        print('Public catalog audit failed; no raw data or internal error emitted.');return 1
if __name__=='__main__':raise SystemExit(main())
