"""Shared six-class evaluation, with explicit denominators and abstentions."""
from collections import Counter

LABELS = ('low','medium','high','missing','unclear','mixed')
LEVELS = set(LABELS[:3])


def predicted_label(profile):
    if profile['status']!='estimated':return profile['status']
    value=profile['value']
    return 'low' if value<.34 else 'medium' if value<.67 else 'high'


def summarize(pairs):
    matrix={gold:{pred:0 for pred in LABELS} for gold in LABELS}
    for gold,pred in pairs:matrix[gold][pred]+=1
    total=len(pairs);predicted=sum(p in LEVELS for _,p in pairs)
    gold_levels=sum(g in LEVELS for g,_ in pairs)
    correct_levels=sum(g==p and g in LEVELS for g,p in pairs)
    return {'cells':total,'exactMatches':sum(g==p for g,p in pairs),
        'sixClassMatchRate':sum(g==p for g,p in pairs)/total if total else None,
        'levelCoverage':predicted/total if total else None,
        'levelPrecision':correct_levels/predicted if predicted else None,
        'supportedLevelRecall':correct_levels/gold_levels if gold_levels else None,
        'wrongLevelEstimates':sum(p in LEVELS and p!=g for g,p in pairs),
        'abstentions':dict(Counter(p for _,p in pairs if p not in LEVELS)),
        'confusionMatrix':matrix}
