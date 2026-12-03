"""Auditable Korean review baseline. Conservative estimates, not a trained classifier."""
from copy import deepcopy
from hashlib import sha256
import json
import re

from .engine import RecommendationError
from .sample_data import FEATURES
from .review_semantics import SEMANTIC_VERSION, TOPIC_HINTS

RULES_VERSION = "ko-review-v8-bound-propositions"
# Explicit topic gates prevent a descriptor for one attribute leaking into another.
TOPICS = {
    "assignment": r"과제|숙제|레포트|리포트",
    "teamwork": r"팀플|팀\s*프로젝트|조별|팀\s*과제|발표",
    "exam": r"시험(?:\s*난이?도)?|고사",
    "difficulty": r"난이도|내용|진도|이해|수업(?=[은이가]?\s*(?:쉽|쉬|어렵|어려))",
    "grading": r"학점|성적|점수|에이|A\+",
    "attendance": r"출석|출결|지각",
    "atmosphere": r"분위기|토론|참여|질문|수업(?=[은이가]?\s*(?:재미|활기|차분))",
}
COMMON = {
    "low": r"없|적[은다음어고기었]|드물|가볍|가벼",
    "medium": r"보통|적당|중간",
    "high": r"많|매주|매번|빈번|잦|빡|폭탄|끊임없이|부담(?:이|은)?\s*(?:크|커)",
}
DESCRIPTORS = {
    "assignment": COMMON,
    "teamwork": {**COMMON, "low": COMMON["low"] + r"|안\s*(?:하|해)|하지\s*않", "medium": COMMON["medium"] + r"|한\s*번", "high": COMMON["high"] + r"|있|여러\s*번|필수"},
    "exam": {**COMMON, "low": COMMON["low"] + r"|쉽|쉬", "high": COMMON["high"] + r"|어렵|어려"},
    "difficulty": {"low": r"쉽|쉬|수월|기초", "medium": COMMON["medium"], "high": r"어렵|어려|심화|빡|복잡|높"},
    "grading": {"low": r"짜|짠|박|엄격|낮|잘\s*안|어렵|어려", "medium": COMMON["medium"], "high": r"후하|후한|후해|넉넉|잘\s*주|높"},
    "attendance": {"low": r"안\s*(?:불|체크|잡)|체크(?:를)?\s*안|하지\s*않|자율|느슨|없", "medium": COMMON["medium"], "high": r"엄격|매번|항상|꼼꼼|필수|빠짐|잡|체크|불러|부르|깐깐|매\s*수업"},
    "atmosphere": {"low": r"조용|차분|딱딱|일방", "medium": COMMON["medium"], "high": r"활기|토론|재미|참여|질문"},
}
LEVELS = {"low": .1, "medium": .5, "high": .9}
TOPIC_PATTERN = re.compile("|".join(f"(?:{v})" for v in TOPICS.values()), re.I)
SEMANTIC_TOPICS = {key:pattern+'|'+TOPIC_HINTS[key] for key,pattern in TOPICS.items()}
SEMANTIC_TOPIC_PATTERN = re.compile('|'.join(f'(?:{v})' for v in SEMANTIC_TOPICS.values()),re.I)


def analysis_fingerprint(cleaned, analyzer, source, revision=None):
    return sha256(json.dumps({"reviews": cleaned, "analyzer": analyzer, "source": source,
                             "algorithmVersion": RULES_VERSION, "modelRevision": revision},
                            ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def clauses(text):
    return [part.strip() for part in re.split(
        r"[.!?。\n;]+|그리고|하지만|반면(?:에)?|다만|(?:는데|지만)(?=\s)",
        text) if part.strip()]


def topic_contexts(clause, feature, topics=TOPICS, topic_pattern=TOPIC_PATTERN, merge_same=False):
    """Use text from a topic to the next topic, with short adjective prefixes."""
    mentions = list(topic_pattern.finditer(clause))
    matches = list(re.finditer(topics[feature], clause, re.I))
    own = {(m.start(),m.end()) for m in matches}
    for match in matches:
        if any(m.start() < match.start() and m.end() >= match.end() for m in mentions):
            continue
        preceding = [m for m in mentions if m.end() <= match.start()]
        if merge_same and preceding and (preceding[-1].start(),preceding[-1].end()) in own:
            continue
        previous = max((m.end() for m in preceding), default=0)
        following = min((m.start() for m in mentions if m.start() >= match.end()
                         and (not merge_same or (m.start(),m.end()) not in own)), default=len(clause))
        start = match.start() if previous else max(0, match.start() - 12)
        yield clause[start:following].strip()


def uncertain_context(text):
    return bool(re.search(
        r"듯|모르|몰라|알\s*수\s*없|이라면|으면|하면|라면|다면|이면|되면|[?？]|농담|반어|비꼬|소문|"
        r"(?:할|될|일|울|을)\s*것(?:이다|입니다)|희망|바란|바라|바람|"
        r"(?:것|거)\s*같|(?:인|한|는)\s*건지|(?:는|을)\s*수도|가능할|"
        r"[다라]고\s*(?:들|해|함|알려)|[다라](?:던데|길래|는데)|[다라]는\s*(?:말|후기)|"
        r"후기(?:만|를)?\s*(?:봤|보|읽)|(?:다른|타)\s*(?:분반|교수)|"
        r"(?:이전|지난)\s*학기|작년|예전|아직.{0,20}(?:전|공지|안\s*나)|"
        r"없.{0,15}(?:ㅋㅋ|ㅎㅎ).{0,20}(?:매주|많|밤샜)|"
        r"(?:다는|라는)\s*(?:건|것은)\s*(?:아니|아님|아닙)|"
        r"발표\s*자료.{0,25}(?:포털|올라|게시|내려받)", text))


def review_contexts(text, feature, topics=TOPICS, topic_pattern=TOPIC_PATTERN, merge_same=False):
    """Shared rule/model scope. Preserve source spans and block hearsay/questions.

    A reported expectation followed by an explicit contrast can inherit its topic
    into the observed clause, but never across a newly mentioned different topic.
    """
    for sentence in re.findall(r'[^.!?。\n;]+[.!?。;]?', text):
        sentence = sentence.strip()
        parts = re.split(r'(?:는데|지만)\s+', sentence, maxsplit=1)
        if len(parts) == 2 and uncertain_context(parts[0]) and not uncertain_context(parts[1]):
            before, observed = parts
            contexts = list(topic_contexts(observed, feature,topics,topic_pattern,merge_same))
            if not contexts and re.search(topics[feature], before) and not topic_pattern.search(observed):
                contexts = [observed]
            for context in contexts:
                yield context, False
            continue
        blocked = uncertain_context(sentence)
        for clause in clauses(sentence):
            for context in topic_contexts(clause, feature,topics,topic_pattern,merge_same):
                yield context, blocked or uncertain_context(context)


def claim_contexts(text):
    """Complete source sentences, not topic-to-topic adjective fragments.

    Preserve shared predicates, compounds and contrast. Questions/hearsay are
    not observations; an observed reversal keeps its full attribution context.
    Long sentences are withheld rather than truncating a final qualification.
    """
    seen=set()
    for match in re.finditer(r'[^.!?。\n;]+[.!?。;]?',text):
        sentence=match.group().strip()
        if not 3<=len(sentence)<=600 or sentence in seen: continue
        reported=bool(re.search(r'[?？]|소문|[다라]고\s*(?:들|알려)|[다라](?:던데|길래)|후기.{0,8}(?:봤|읽)|직접.{0,10}(?:아니|않)',sentence))
        if reported:
            parts=re.split(r'(?:는데|지만)\s+',sentence,maxsplit=1)
            if not (len(parts)==2 and uncertain_context(parts[0]) and not uncertain_context(parts[1])): continue
        # Independent coordinated predicates must not borrow each other's
        # descriptors. Keep the exact source ending and retain the whole parent.
        segments=[]
        for comma in sentence.split(','):
            start=0
            for boundary in re.finditer(r'(?:지만|는데|고)(?=\s)',comma):
                segments.append(comma[start:boundary.end()].strip());start=boundary.end()
            segments.append(comma[start:].strip())
        for claim in segments:
            if not 3<=len(claim)<=600 or (claim,sentence) in seen: continue
            if reported:
                # A quote before an observed reversal remains hearsay. Never
                # turn the shortened '-다고' prefix into an observed assertion.
                observed=re.split(r'(?:는데|지만)\s+',sentence,maxsplit=1)[1]
                if claim not in observed:continue
            seen.add((claim,sentence))
            yield claim,sentence


def claim_spans(text):
    return list(dict.fromkeys(claim for claim,_ in claim_contexts(text)))


def classify_context(text, feature):
    # '끊임없이/어김없이/빠짐없이' are not absence, despite containing '없'.
    text = re.sub(r"끊임없이", "많이", text)
    text = re.sub(r"(?:어김|빠짐)없이", "항상", text)
    if uncertain_context(text):
        return None
    # A negated absence doesn't establish quantity; do not invert it into 'many'.
    if re.search(r"없(?:지|지는)\s*않|안\s*없|않(?:은|는)\s*건|안\s*(?:하|해).{0,12}(?:아니|아님)", text):
        return None
    if re.search(r'(?:다는|라는)\s*(?:건|것은|건은)?\s*(?:아니|아님)', text):
        return None
    for pattern, level in [
        (r"많(?:지|지는)\s*않|안\s*많", "low"),
        (r"적(?:지|지는)\s*않|안\s*적", "high"),
        (r"어렵(?:지|지는)\s*않|어려운\s*편은\s*아니", "low"),
        (r"쉽(?:지|지는)\s*않", "high"),
    ]:
        if re.search(pattern, text):
            return LEVELS[level]
    if feature == "attendance" and not re.search(r"아니|아닌|아님|아닙", text) and re.search(DESCRIPTORS[feature]["low"], text):
        return .1
    if feature == "teamwork" and re.search(r"안\s*(?:하|해)|하지\s*않", text):
        return .1
    if feature == 'teamwork' and re.search(r'한\s*번', text) and not re.search(r'없|여러\s*번|매주|아니|아님|아닙|않', text):
        return .5
    if feature == 'assignment' and not re.search(r'아니|아님|아닙|않|' + COMMON['high'], text):
        if re.search(r'손에\s*꼽(?:을|는|힐)',text):
            return .1
        if re.search(r'(?:^|\s)0\s*(?:개|번|회)', text):
            return .1
        if re.search(r'(?:한\s*학기|학기\s*중).{0,12}(?:한|두|1|2)\s*(?:번|회)만', text):
            return .1
    # General unsupported negations, hypotheticals and hearsay are abstentions.
    if re.search(r"않|아닌|아니|아님|아닙|(?:^|\s)안\s*(?:후|넉넉|쉽|쉬|어렵|어려|엄격|많|적|하|해|높|낮|재미|활기|조용|차분|빡)", text):
        return None
    matches = {LEVELS[name] for name, pattern in DESCRIPTORS[feature].items() if re.search(pattern, text)}
    return next(iter(matches)) if len(matches) == 1 else None


def rule_votes(text, feature):
    votes, mentioned = [], False
    for context, blocked in review_contexts(text, feature):
        mentioned = True
        value = None if blocked else classify_context(context, feature)
        if value is not None:
            votes.append({"value": value, "quote": context[:180], "method": "rules"})
    return votes, mentioned


def semantic_contexts(text, feature):
    """Inspect explicit topic spans and unscoped clauses for implicit meanings.

    A different explicit topic cannot leak into this feature. Unscoped clauses
    are instead routed by the embedding model; no topic keyword is required.
    """
    explicit = list(review_contexts(text,feature,SEMANTIC_TOPICS,SEMANTIC_TOPIC_PATTERN,True))
    seen = set()
    for context, blocked in explicit:
        if not blocked and context not in seen:
            seen.add(context)
            yield context, True
    for sentence in re.findall(r'[^.!?。\n;]+[.!?。;]?', text):
        if uncertain_context(sentence):
            continue
        for clause in clauses(sentence):
            if SEMANTIC_TOPIC_PATTERN.search(clause) or clause in seen:
                continue
            seen.add(clause)
            yield clause, False


def review_votes(text, feature, *, analyzer='rules', embedder=None):
    """Grounded production claims, with a legacy adapter path for baseline tests.

    The rules-only baseline remains available. A missing/failed model is never
    silently replaced with rules. A ready model can abstain on a particular span.
    """
    if analyzer != 'rules' and getattr(embedder,'whole_review_required',False) is True:
        # Whole-review instruction extraction bypasses ALL lexical routing,
        # grammatical overrides, NLI templates, and rule fallbacks.
        from .review_instruct import InstructUnavailable
        from .review_embeddings import EmbeddingUnavailable
        try:
            return embedder.vote(text,feature),embedder.extractor.mentioned(text,feature)
        except InstructUnavailable as error:
            raise EmbeddingUnavailable(str(error)) from error
    rules, mentioned = rule_votes(text, feature)
    if analyzer == 'rules':
        return rules, mentioned
    if getattr(embedder,'grounding_required',False) is True:
        # Production: neutral/unsupported NLI results MUST remain unknown.
        # Rules and cosine similarity cannot override a missing assertion.
        if len({v['value'] for v in rules})>1: return rules,True
        grounded=embedder.vote(text,feature)
        grounded=[v for v in grounded if v.get('quote') and v['quote'] in text]
        # A bounded grammatical negative is handled explicitly and recorded as
        # rules, not disguised as model entailment. This is not a general model
        # abstention fallback: positive/ambiguous statements still need NLI.
        if feature=='assignment':
            from .review_claims import restricted_assignment_low_claim
            for claim,_ in claim_contexts(text):
                if (not uncertain_context(claim) and not restricted_assignment_low_claim(claim)
                    and not re.search(r'않(?:을|겠|길|기)|희망|바라|바란|바람|[다라]고|다는',claim)
                    and re.search(r'(?:과제|숙제|제출물)(?:량|[은는이가도])?\s*(?:그리\s*)?많(?:지|지는)\s*않',claim)):
                    grounded.append({'value':.1,'quote':claim,'method':'rules','grammar':'direct-negative-quantity'})
        return grounded, mentioned or bool(grounded)
    candidates = list(semantic_contexts(text, feature))
    semantic = embedder.vote(text, feature) if candidates else []
    semantic = [v for v in semantic if v.get('quote') and v['quote'] in text
                and any(v['quote'] in context or context in v['quote'] for context, _ in candidates)]
    rule_values = {v['value'] for v in rules}
    model_values = {v['value'] for v in semantic}
    if len(rule_values) > 1:
        return rules, True  # Do not let a single semantic winner hide contradictions.
    if len(model_values) > 1:
        return semantic, True
    if semantic:
        if rules and rule_values != model_values:
            return [{**v, 'correction':'explicit-rule-polarity',
                     'semanticValue':semantic[0]['value']} for v in rules], True
        return semantic, True
    return [{**v, 'fallback':'semantic-abstention'} for v in rules], mentioned


def validate_reviews(reviews, catalog, *, max_reviews=100):
    if not isinstance(reviews, list) or len(reviews) > max_reviews:
        raise RecommendationError(f"강의평은 최대 {max_reviews}개까지 분석할 수 있어요.", "invalid_reviews")
    section_ids = {s["id"] for c in catalog for s in c["sections"]}
    cleaned, ids, fingerprints = [], set(), set()
    for review in reviews:
        if not isinstance(review, dict) or set(review) - {"id", "sectionId", "text"}:
            raise RecommendationError("강의평에는 id, sectionId, text만 입력해 주세요.", "invalid_reviews")
        identifier, section_id, text = (review.get(k) for k in ("id", "sectionId", "text"))
        if not isinstance(identifier, str) or not identifier.strip() or not 1 <= len(identifier) <= 64 or identifier in ids:
            raise RecommendationError("강의평 id는 중복 없는 1~64자 문자열이어야 해요.", "invalid_reviews")
        if not isinstance(section_id, str) or section_id not in section_ids:
            raise RecommendationError("분석 대상 목록에 없는 분반이에요. 과목 연결 정보를 확인해 주세요.", "invalid_reviews")
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 2000:
            raise RecommendationError("강의평 본문은 1~2,000자여야 해요.", "invalid_reviews")
        try:
            identifier.encode('utf-8')
            text.encode('utf-8')
        except UnicodeEncodeError as error:
            raise RecommendationError("강의평 ID와 본문에는 유효한 Unicode 문자를 사용해 주세요.", "invalid_reviews") from error
        ids.add(identifier)
        fingerprint = (section_id, re.sub(r"\s+", " ", text.strip()))
        if fingerprint in fingerprints:
            continue
        fingerprints.add(fingerprint)
        cleaned.append({"id": identifier, "sectionId": section_id, "text": text.strip()})
    return cleaned, len(reviews) - len(cleaned)


def analyze_reviews(reviews, catalog, *, analyzer="rules", embedder=None, source="synthetic", max_reviews=100,
                    progress=None, cancel_check=None, vote_cache=None):
    cleaned, duplicates = validate_reviews(reviews, catalog, max_reviews=max_reviews)
    if analyzer not in ("rules", "sbert-hybrid"):
        raise RecommendationError("지원하지 않는 강의평 분석 방식이에요.")
    if analyzer == "sbert-hybrid" and embedder is None:
        from .review_embeddings import get_embedder
        embedder = get_embedder()
    if cancel_check: cancel_check()
    if vote_cache is None and analyzer == 'sbert-hybrid' and callable(getattr(embedder, 'prepare', None)):
        embedder.prepare([r['text'] for r in cleaned])
    completed, prepared_texts = 0, set()
    method_counts = {'sbert':0, 'nli':0, 'llm':0, 'rules':0, 'corrections':0, 'fallbacks':0}
    profiles = {}
    for course in catalog:
        for section in course["sections"]:
            relevant = [r for r in cleaned if r["sectionId"] == section["id"]]
            feature_profiles = {}
            for key in FEATURES:
                evidence, mention_count, ambiguous = [], 0, False
                for review in relevant:
                    if cancel_check: cancel_check()
                    cached = vote_cache.read(review['text'],key) if vote_cache else None
                    if cached is None:
                        if vote_cache is not None and analyzer=='sbert-hybrid' and review['text'] not in prepared_texts:
                            if callable(getattr(embedder,'prepare',None)): embedder.prepare([review['text']])
                            prepared_texts.add(review['text'])
                        votes, mentioned = review_votes(review["text"], key, analyzer=analyzer, embedder=embedder)
                        if cancel_check: cancel_check()
                        if vote_cache: vote_cache.write(review['text'],key,{'votes':votes,'mentioned':mentioned})
                    else:
                        votes, mentioned = cached['votes'], cached['mentioned']
                    completed += 1
                    if progress: progress(completed,len(cleaned)*len(FEATURES))
                    mention_count += bool(mentioned)
                    # One vote per review; contradictory clauses are not extra votes.
                    values = {v["value"] for v in votes}
                    if len(values) > 1:
                        ambiguous = True
                        continue
                    if votes:
                        evidence.append({"reviewId": review["id"], **votes[0]})
                        method_counts[votes[0]['method']] += 1
                        method_counts['corrections'] += bool(votes[0].get('correction'))
                        method_counts['fallbacks'] += bool(votes[0].get('fallback'))
                values = [item["value"] for item in evidence]
                mixed = bool(values and max(values) - min(values) > .6)
                # Don't turn conflicting 'low' and 'high' opinions into factual 'medium'.
                value = round(sum(values) / len(values), 3) if values and not mixed and not ambiguous else None
                feature_profiles[key] = {
                    "value": value, "status": "mixed" if mixed or ambiguous else "estimated" if value is not None else "unclear" if mention_count else "missing",
                    "support": len(evidence), "mentions": mention_count,
                    "coverage": round(len(evidence) / len(relevant), 3) if relevant else 0,
                    "evidence": evidence[:3],
                }
            profiles[section["id"]] = {
                "sectionId": section["id"], "courseId": course["id"], "courseName": course["name"],
                "professor": section["professor"], "reviewCount": len(relevant),
                "features": {k: v["value"] for k, v in feature_profiles.items()},
                "featureProfiles": feature_profiles,
            }
    revision = getattr(embedder, "model_revision", "test-adapter" if embedder else None)
    analysis_revision = getattr(embedder,'analysis_revision',revision)
    fingerprint = analysis_fingerprint(cleaned, analyzer, source, analysis_revision)
    grounding = {}
    strategy = SEMANTIC_VERSION
    if getattr(embedder,'whole_review_required',False) is True:
        from .review_instruct import POLICY
        strategy = POLICY
    if getattr(embedder,'grounding_required',False) is True:
        from .review_embeddings import semantic_status
        status=semantic_status()
        grounding={'classifierModel':status['model'],'classifierRevision':status['revision'],
                   'groundingPolicy':status['policy']}
    return {"profiles": profiles, "meta": {
        "reviewCount": len(cleaned), "duplicatesRemoved": duplicates, "analyzer": analyzer,
        "algorithmVersion": RULES_VERSION, "source": source, "fingerprint": fingerprint,
        "embeddingsConnected": analyzer == "sbert-hybrid", "model": getattr(embedder, "model_name", None),
        "modelRevision": revision,
        'analysisRevision':analysis_revision, **grounding,
        "analysisStrategy": strategy if analyzer == 'sbert-hybrid' else 'rules-only',
        "embeddingEvidenceCount": method_counts['sbert'],
        'nliEvidenceCount':method_counts['nli'],
        'llmEvidenceCount':method_counts['llm'],
        'modelEvidenceCount':method_counts['sbert']+method_counts['nli']+method_counts['llm'],
        "ruleEvidenceCount": method_counts['rules'],
        "ruleCorrectionCount": method_counts['corrections'],
        "ruleFallbackCount": method_counts['fallbacks'],
        "warning": "성향은 실험적 추정값입니다. 근거 수·커버리지는 정확도나 신뢰 확률이 아닙니다.",
    }}


def apply_profiles(catalog, analysis):
    updated = deepcopy(catalog)
    for course in updated:
        for section in course["sections"]:
            profile = analysis["profiles"][section["id"]]
            section["features"] = profile["features"] if any(v is not None for v in profile["features"].values()) else None
            section["evidenceCount"] = profile["reviewCount"]
            section["featureSource"] = f"review-{analysis['meta']['analyzer']}"
            section["reviewProfile"] = profile
    return updated
