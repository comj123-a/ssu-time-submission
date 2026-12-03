"""Same-budget synthetic DFS/CP-SAT comparison; not a real-school speed claim."""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.benchmark_journey import fixture, checked_run
from backend.app.journey_solver import load_cp_model
from backend.app.journey_candidates import MAX_ELECTIVE_COURSES


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT/'artifacts/solver-benchmark.json')
    args = parser.parse_args()
    target = args.output.resolve()
    if not target.is_relative_to((ROOT/'artifacts').resolve()):
        parser.error('output must stay in artifacts/')
    load_cp_model()  # Warm both engines before timing. Fail rather than benchmark a fallback.
    req, courses = fixture()
    locked = deepcopy(req)
    locked['pins'] = {c['id']: c['sections'][0]['id'] for c in courses[:8]}
    blocked = deepcopy(locked)
    blocked['preferences']['blockedTimes'] = [{'day': 0, 'start': 540, 'end': 1440}]
    results = []
    for name, request in [('8x12 sections + 40 electives', req), ('same with 8 locks', locked),
                          ('locked section conflicts with personal time', blocked)]:
        for engine in ('legacy', 'ortools'):
            results.append(checked_run(name, request, courses, solver=engine,
                                       max_nodes=12000, max_seconds=1))
    report = {'ok': True, 'synthetic': True, 'warmImport': True,
              'limits': {'seconds': 1, 'legacyVisitsOrCpCandidateCap': 12000, 'electivePool': MAX_ELECTIVE_COURSES},
              'notes': ['nodes measures different work: DFS visits vs CP evaluated combinations',
                        'single local run; no universal speedup, global optimality or real-school accuracy claim'],
              'results': results}
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
