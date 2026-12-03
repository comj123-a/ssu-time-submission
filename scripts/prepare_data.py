"""Local-only catalog/review/personal-policy preparation. Never contacts a school or downloads a model."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.app.prepared_data import PreparedStore, parse_schedule, catalog_from_lookup, ReviewEnvelope, PersonalPolicy
from backend.app.data_contracts import CatalogEnvelope, parse_catalog
from backend.app.storage import Store, now
from backend.app.school_reviews import SchoolReviewStore
from backend.app.review_preflight import check_reviews


def read_file(path, limit):
    path = Path(path)
    if path.stat().st_size > limit: raise ValueError('file too large')
    return path.read_bytes()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', help='Explicit separate preparation SQLite database; default is local app database')
    commands = parser.add_subparsers(dest='command', required=True)
    catalog = commands.add_parser('catalog'); catalog.add_argument('path')
    lookup = commands.add_parser('lookup'); lookup.add_argument('path'); lookup.add_argument('--rights-confirmed',action='store_true')
    reviews = commands.add_parser('reviews'); reviews.add_argument('path')
    reviews.add_argument('--analyzer', choices=['rules', 'sbert-hybrid'], default='sbert-hybrid')
    review_check = commands.add_parser('reviews-check', help='Read-only checks; no database or model required')
    review_check.add_argument('path')
    review_check.add_argument('--catalog-file', required=True, help='Exact catalog JSON used to prepare the reviews')
    review_template = commands.add_parser('review-template')
    review_template.add_argument('--catalog', required=True)
    policy = commands.add_parser('bind'); policy.add_argument('path'); policy.add_argument('--user', required=True)
    policy.add_argument('--analysis', help='Prepared analysis fingerprint from reviews command')
    school_export = commands.add_parser('school-export')
    school_export.add_argument('--user', required=True)
    school_export.add_argument('--rights-confirmed', action='store_true')
    school_bind = commands.add_parser('school-bind')
    school_bind.add_argument('--user', required=True)
    school_bind.add_argument('--analysis', required=True)
    school_unbind = commands.add_parser('school-unbind')
    school_unbind.add_argument('--user', required=True)
    schedule = commands.add_parser('schedule'); schedule.add_argument('text')
    schema = commands.add_parser('schema'); schema.add_argument('kind', choices=['catalog','reviews','policy'])
    args = parser.parse_args()
    try:
        if args.command == 'schema':
            result={'schema':{'catalog':CatalogEnvelope,'reviews':ReviewEnvelope,'policy':PersonalPolicy}[args.kind].model_json_schema()}
        elif args.command == 'reviews-check':
            catalog = parse_catalog(read_file(args.catalog_file, 2_000_000))
            result = check_reviews(read_file(args.path, 5_000_000), catalog)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result['ok'] else 1
        elif args.command == 'schedule':
            result = {'meetings':parse_schedule(args.text), 'schoolFormatVerified':False}
        else:
            prepared = PreparedStore(Store(args.database))
            if args.command == 'catalog': result = prepared.import_catalog(read_file(args.path, 2_000_000))
            elif args.command == 'review-template':
                source = prepared.catalog(args.catalog)
                course, section = source.courses[0], source.courses[0].sections[0]
                result = {'template': {
                    'schemaVersion':'ssu-reviews-v1', 'catalogFingerprint':args.catalog,
                    'provenance':{'kind':'synthetic' if source.provenance.kind=='synthetic' else 'authorized-provided',
                        'capturedAt':now(), 'rightsConfirmed':False, 'label':'사용 허용된 원문 출처를 기입'},
                    'storageConsent':False,
                    'reviews':[{'id':'review-001','courseCode':course.code,'courseName':course.name,
                        'professors':list(section.professors),'term':source.term.model_dump(),
                        'sectionId':section.id,'text':''}]},
                    'message':'template 객체만 파일에 복사하세요. 실제 원문/식별 정보로 수정하고 권한·저장 동의를 확인해야 수입할 수 있습니다.'}
            elif args.command == 'lookup':
                normalized=catalog_from_lookup(read_file(args.path,2_000_000),rights_confirmed=args.rights_confirmed)
                result=prepared.import_catalog(normalized.model_dump_json())
            elif args.command == 'reviews': result = prepared.import_reviews(read_file(args.path, 5_000_000), analyzer=args.analyzer)
            elif args.command in ('school-export','school-bind','school-unbind'):
                with prepared.store.connection() as db:
                    row = db.execute('SELECT id,mode,snapshot FROM users WHERE id=?', (args.user,)).fetchone()
                if not row or row['mode'] != 'usaint':
                    raise ValueError('explicit local school user required')
                current = {'id':row['id'], 'mode':row['mode'], 'snapshot':json.loads(row['snapshot'])}
                school_reviews = SchoolReviewStore(prepared.store)
                if args.command == 'school-export':
                    result = school_reviews.export_catalog(current, rights_confirmed=args.rights_confirmed)
                elif args.command == 'school-bind':
                    result = school_reviews.bind(current, args.analysis)
                else:
                    result = school_reviews.unbind(current)
            else: result = prepared.bind_policy(args.user, read_file(args.path, 300_000), analysis_id=args.analysis)
        print(json.dumps({'ok':True, **result}, ensure_ascii=False, indent=2))
        return 0
    except Exception:
        # Pydantic and native exceptions can include raw reviews or private filenames.
        print(json.dumps({'ok':False, 'message':'규격·출처 권한·저장 동의·정확한 식별 정보·모델 준비·개인 조건·DB를 확인하세요. 입력 원문과 내부 오류는 출력하지 않습니다.'}, ensure_ascii=False))
        return 1


if __name__ == '__main__': raise SystemExit(main())
