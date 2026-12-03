"""Conservative search reduction; never changes the underlying course catalog."""
import json

from .engine import conflicts

MAX_ELECTIVE_COURSES = 36


def equivalent_sections(sections):
    """Keep the lexicographically greatest ID for exact ranking-equivalent rows.

Same course, professor, meetings and full feature dictionary => identical choice.
The existing final tie breaker prefers the greatest plan ID. Pins are filtered
first. Raw catalog/other professors remain available to search and saved plans.
    """
    representatives = {}
    for section in sections:
        key = (section.get('professor', '').strip(),
               tuple(sorted((m['day'], m['start'], m['end']) for m in section['meetings'])),
               json.dumps(section.get('features'), sort_keys=True, ensure_ascii=False))
        previous = representatives.get(key)
        if previous is None or section['id'] > previous['id']:
            representatives[key] = section
    return sorted(representatives.values(), key=lambda section: section['id'])


def compatible_elective_sections(course, sections, required_groups):
    # Check only small mandatory domains to bound preprocessing. This necessary
    # pairwise test does not claim that a joint timetable has been proved.
    if course.get('requiredGroup') and any(c.get('requiredGroup') == course['requiredGroup'] for c, _ in required_groups):
        return []
    small_domains = [choices for _, choices in required_groups if len(choices) <= 4]
    return [s for s in sections if all(any(not conflicts(s, [other]) for other in choices)
                                      for choices in small_domains)]
