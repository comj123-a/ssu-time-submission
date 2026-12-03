"""Bounded, proven conflict subsets of an already exhaustively infeasible selection."""
from time import monotonic
from .engine import conflicts


def conflict_core(groups, *, max_nodes=5000, max_seconds=.15):
    # The caller has already proved this full set impossible. A budget timeout must
    # never be treated as a proof that a smaller subset is impossible.
    core = list(groups)
    deadline = monotonic() + max_seconds
    nodes = 0

    def feasible(subset):
        ordered = sorted(subset, key=lambda item: len(item[1]))

        def visit(index, chosen):
            nonlocal nodes
            if nodes >= max_nodes or monotonic() >= deadline:
                return None
            nodes += 1
            if index == len(ordered):
                return True
            for section in ordered[index][1]:
                if conflicts(section, chosen):
                    continue
                found = visit(index + 1, [*chosen, section])
                if found is not False:
                    return found
            return False

        return visit(0, [])

    complete = True
    for group in list(core):
        trial = [g for g in core if g is not group]
        status = feasible(trial)
        if status is None:
            complete = False
            break
        if status is False:
            core = trial
    return {'courses': [{'id': c['id'], 'name': c['name']} for c, _ in core],
            'minimal': complete, 'scope': 'current-allowed-sections'}
