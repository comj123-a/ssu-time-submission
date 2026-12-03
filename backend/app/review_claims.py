"""Bind a proposition to the requested attribute before learned inference.

These guards never assign a level. They distinguish amount from quality,
attendance from a class number, and learning difficulty from satisfaction.
"""
import re

ANCHORS={
 'assignment':r'과제|숙제|보고서|레포트|리포트|제출|마감',
 'teamwork':r'팀플|팀\s*프로젝트|조별|조원|협업|역할을\s*나누|발표|회의',
 'exam':r'시험|고사|기말|중간고사|문항',
 'difficulty':r'난이?도|이해|개념|진도|따라가|배경\s*지식|기초\s*지식|노베|내용',
 'grading':r'학점|성적|점수|등급|에이|A[+\-]?',
 'attendance':r'출석(?!\s*번호)|출결|지각|결석|호명|이름을?\s*(?:부르|불러|확인|체크)',
 'atmosphere':r'분위기|토론|참여|질문|의견을?\s*(?:나누|주고받)|손을?\s*들|조용|차분|활기|활발|시끌|떠들',
}
PREDICATES={
 'assignment':r'많|적|드물|없|매주|매번|빈번|잦|부담|버겁|버거|가볍|가벼|쌓|산더미|폭탄|마감|주말|밤|시간|손에\s*꼽|(?:한|두|세|\d+)\s*(?:번|회|개)',
 'exam':r'쉽|쉬|어렵|어려|난이?도|단순|보통|평이|부담|빡|수월|힘들|벅|까다로|헷갈|없|준비.{0,12}(?:양|시간)',
 'difficulty':r'쉽|쉬|어렵|어려|수월|벅|복잡|기초|심화|높|낮|보통|적당|힘들|갈\s*만|할\s*만',
 'grading':r'후하|후한|후해|짜|짠|박하|박한|박해|엄격|관대|넉넉|인색|보통|적당|너그|깐깐|퍼주|에이.{0,8}(?:많|적)|A.{0,8}(?:많|적)',
 'attendance':r'엄격|자율|느슨|꼼꼼|깐깐|감점|벌점|패널티|보통|매번|매\s*수업|항상|안\s*(?:불|체크)|없|빠짐없이',
}


def restricted_assignment_low_claim(text):
    return bool(re.search(r'(?:코딩|프로그래밍|실습)\s*과제.{0,12}(?:없|적|드물|많(?:지|지는)\s*않|안\s*내|내지\s*않)',text))


def eligible_claim(text,feature):
    if not re.search(ANCHORS[feature],text,re.I):return False
    if feature in PREDICATES and not re.search(PREDICATES[feature],text,re.I):return False
    if feature=='assignment' and restricted_assignment_low_claim(text):return False
    if feature=='teamwork' and re.search(r'발표\s*(?:자료|슬라이드)',text) and not re.search(r'발표를?\s*(?:하|했)|학생.{0,8}발표',text):
        return False
    return True
