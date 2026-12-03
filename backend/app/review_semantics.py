"""Analysis policy identity and clause-scoping hints.

Embeddings retrieve candidates; review_grounding checks supported claims.
No cosine threshold assigns a feature level.
"""

SEMANTIC_VERSION = 'embedding-retrieval-nli-v2'

# Topic hints only scope clauses; they never assign low/medium/high values.
TOPIC_HINTS = {
    'assignment':r'보고서|제출물|제출할\s*작업|마감',
    'teamwork':r'조원|협업|역할을\s*나누|회의',
    'exam':r'기말|중간고사|문항',
    'difficulty':r'개념|따라가|배경\s*지식',
    'grading':r'등급|에이\s*비율',
    'attendance':r'호명|결석|이름을\s*부',
    'atmosphere':r'의견을\s*(?:나누|주고받)|손을\s*들',
}
