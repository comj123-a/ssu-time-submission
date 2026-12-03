"""Bounded, deterministic alternatives among measured feasible combinations.

A is the original main-score winner. B/C trade a little score for differences;
they are not advertised as the globally second/third highest-scoring plans.
Only compact metrics/IDs are retained; review text is never copied here.
"""
from heapq import heappush, heapreplace, heapify

PER_OBJECTIVE_LIMIT = 64


class AlternativePool:
    def __init__(self):
        self.heaps = {}
        self.ids = {}

    def add(self, kind, key, plan, identity):
        heap = self.heaps.setdefault(kind, [])
        ids = self.ids.setdefault(kind, {})
        previous = ids.get(identity)
        if previous is not None:
            if key <= previous:
                return
            heap[:] = [e for e in heap if e[1] != identity]
            heapify(heap)
        entry = (key, identity, plan)
        if len(heap) < PER_OBJECTIVE_LIMIT:
            heappush(heap, entry)
        elif key > heap[0][0]:
            del ids[heapreplace(heap, entry)[1]]
        else:
            return
        ids[identity] = key

    def candidates(self):
        return {entry[2]['id']: entry[2] for heap in self.heaps.values() for entry in heap}.values()


def signature(plan, sections, courses):
    # An ID/분반 label alone is not an alternative. A different teacher, meeting
    # or course is. Same teacher/time with different review features is one choice.
    return tuple(sorted((courses[sid]['id'], sections[sid].get('professor', '').strip(),
        tuple(sorted((m['day'], m['start'], m['end']) for m in sections[sid]['meetings'])))
        for sid in plan['sectionIds']))


def choose_alternatives(first, pool, coefficients, sections, courses, *, limit=3):
    score = lambda p: sum(a*b for a, b in zip(p['objectives'], coefficients))
    available = {}
    for plan in pool.candidates():
        sig = signature(plan, sections, courses)
        key = (score(plan), plan['objectives'][0], -plan['metrics']['gapMinutes'], plan['id'])
        if sig not in available or key > available[sig][0]:
            available[sig] = (key, plan)
    selected = [first]
    signatures = [signature(first, sections, courses)]
    available.pop(signatures[0], None)
    while available and len(selected) < limit:
        def utility(item):
            sig, (key, candidate) = item
            # Compare course/teacher/time triples, not opaque section IDs.
            distance = min(1-len(set(sig) & set(other))/max(len(sig), len(other)) for other in signatures)
            days = set(candidate['metrics']['dayList'])
            pattern_difference = min(len(days ^ set(p['metrics']['dayList'])) / 5 for p in selected)
            # Only break equal quality/diversity ties; neither 5-day attendance nor
            # a free day gets an absolute bonus. A remains the main-score winner.
            return (.85*key[0] + .15*distance, pattern_difference, *key)
        sig, (_, plan) = max(available.items(), key=utility)
        selected.append(plan)
        signatures.append(sig)
        del available[sig]
    return selected
