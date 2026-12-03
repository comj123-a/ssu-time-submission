"""Small measured explanations. No invented review facts or satisfaction probabilities."""
from .sample_data import FEATURES

DAYS = ['월', '화', '수', '목', '금']


def score_breakdown(plan, weights, requested, applied):
    labels=(('taste','수업 취향'),('attendance','등교 패턴'),('time','선호 시간'),
            ('gaps','수업 사이 빈 시간'),('general','교양 관심·이수'))
    components=[{'key':key,'label':label,'value':round(value*100,6),
        'weight':round(weight*100,6),'contribution':round(value*weight*100,6)}
        for (key,label),value,weight in zip(labels,plan['objectives'],weights)]
    return {'requestedPriority':requested,'appliedPriority':applied,'components':components,
        'total':plan['score'],'rounding':'합산 후 정수 반올림','isProbability':False,
        'evidenceCoverage':plan['metrics']['evidenceCoverage'],
        'notice':'조건에 따른 비교 점수입니다. 만족 확률이나 강의평 분석 정확도가 아니에요.'}


def clock(minutes):
    return f'{minutes//60:02}:{minutes%60:02}'


def plan_summary(plan, baseline, preferences, distribution):
    metrics = plan['metrics']
    wanted_days = preferences.get('preferredFreeDays', [])
    met = [d for d in wanted_days if d in metrics['freeDays']]
    missed = [d for d in wanted_days if d not in metrics['freeDays']]
    highlights = [('/'.join(DAYS[d] for d in met) + '요일 공강') if met
        else f"주 {metrics['days']}일 등교"]
    mode = preferences.get('timeMode', 'any')
    if mode == 'late':
        highlights.append('첫 수업 ' + clock(metrics['earliestStart']))
    else:
        highlights.append('마지막 수업 ' + clock(metrics['latestEnd']))
    matches = [(section, match) for section in plan['sections'] for match in section['matches']]
    known = [(s, m) for s, m in matches if m['actual'] is not None]
    active = any(item.get('value') is not None and item.get('weight', 1) > 0
        for item in preferences.get('targets', {}).values())
    good_features = {m['feature'] for _, m in known if m['fit'] >= 70}
    if good_features:
        feature = sorted(good_features, key=lambda key: (
            -preferences.get('targets', {}).get(key, {}).get('weight', 1), key))[0]
        good = {s['id'] for s, m in known if m['feature'] == feature and m['fit'] >= 70}
        highlights.append(f'{FEATURES[feature]} 선호 반영 {len(good)}개 수업')
    compromises = []
    if plan['shortfallCredits']:
        compromises.append(f"목표보다 {plan['shortfallCredits']:g}학점 부족")
    if missed:
        compromises.append('/'.join(DAYS[d] for d in missed) + '요일은 수업이 있어요')
    mismatch = sorted(((s, m) for s, m in known if m['fit'] < 70),
        key=lambda pair: (-(100-pair[1]['fit'])*pair[1]['importance'], pair[0]['courseName']))
    if mismatch:
        s, m = mismatch[0]
        compromises.append(s['courseName'] + ': ' + FEATURES[m['feature']] + ' 선호는 일부 양보')
    status = ('partial' if len(known) < len(matches) else 'known') if known else 'missing' if active else 'indifferent'
    if status == 'missing':
        compromises.append('선택한 취향 항목은 강의평 근거 부족')
    elif status == 'partial':
        compromises.append('일부 수업 취향은 강의평 근거 부족')
    comparisons = []
    if plan['id'] != baseline['id']:
        before = {s['courseId']: s for s in baseline['sections']}
        after = {s['courseId']: s for s in plan['sections']}
        added = [s['courseName'] for cid, s in after.items() if cid not in before]
        removed = [s['courseName'] for cid, s in before.items() if cid not in after]
        if added:
            comparisons.append('교양 ' + ', '.join(removed) + ' → ' + ', '.join(added))
        teachers = [s['courseName'] for cid, s in after.items() if cid in before and s['professor'] != before[cid]['professor']]
        times = [s['courseName'] for cid, s in after.items() if cid in before and
            sorted((m['day'], m['start'], m['end']) for m in s['meetings']) !=
            sorted((m['day'], m['start'], m['end']) for m in before[cid]['meetings'])]
        if teachers: comparisons.append('교수 변경 · ' + ', '.join(teachers))
        elif times: comparisons.append('수업 시간 변경 · ' + ', '.join(times))
        first = baseline['metrics']
        day_delta = metrics['days'] - first['days']
        gap_delta = metrics['gapMinutes'] - first['gapMinutes']
        if day_delta:
            comparisons.append(f"첫 번째 안보다 등교 {abs(day_delta)}일 {'줄임' if day_delta < 0 else '늘어남'}")
        if gap_delta:
            comparisons.append(f"수업 사이 빈 시간 {abs(gap_delta)}분 {'줄임' if gap_delta < 0 else '늘어남'}")
        if metrics['latestEnd'] != first['latestEnd']:
            comparisons.append('마지막 수업 ' + clock(metrics['latestEnd']))
    return {'highlights': highlights[:3], 'compromises': compromises[:3],
        'comparison': comparisons[:2], 'tasteEvidenceStatus': status}
