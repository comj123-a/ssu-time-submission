"""Offline import preparation only. No DB mutation, fetching or verified eligibility claims."""
from datetime import datetime
from hashlib import sha256
import json
from typing import Annotated, Literal
import unicodedata
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, model_validator
from .schedule_window import START_MINUTE, END_MINUTE

Identifier = Annotated[StrictStr, Field(min_length=1,max_length=80,pattern=r'^[A-Za-z0-9][A-Za-z0-9._:-]*$')]
def nonblank(value):
    if not value.strip():raise ValueError('text must not be blank')
    return value


Name = Annotated[StrictStr, Field(min_length=1,max_length=200),AfterValidator(nonblank)]
Credits = Annotated[float,Field(strict=True,gt=0,le=6,allow_inf_nan=False)]


class Contract(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)


class Term(Contract):
    year: Annotated[StrictInt,Field(ge=2000,le=2100)]
    semester: Literal['1','2','summer','winter']


class Provenance(Contract):
    kind: Literal['synthetic','authorized-provided','usaint-adapter']
    capturedAt: datetime
    label: Name
    # Caller assertions are not evidence that the service verified a real source.
    rightsConfirmed: StrictBool = False


class Meeting(Contract):
    day: Annotated[StrictInt,Field(ge=0,le=6)]
    start: Annotated[StrictInt,Field(ge=0,le=1439)]
    end: Annotated[StrictInt,Field(ge=1,le=1440)]

    @model_validator(mode='after')
    def order(self):
        if self.start>=self.end:raise ValueError('meeting start must precede end')
        return self


class Eligibility(Contract):
    status: Literal['eligible','ineligible','unknown'] = 'unknown'
    reason: Name
    source: Name


class Offering(Contract):
    id: Identifier
    division: Annotated[StrictStr,Field(min_length=1,max_length=30),AfterValidator(nonblank)]
    professors: Annotated[list[Name],Field(min_length=1,max_length=6)]
    delivery: Literal['scheduled','asynchronous','unknown'] = 'scheduled'
    meetings: Annotated[list[Meeting],Field(max_length=14)]
    eligibility: Eligibility
    scheduleText: Annotated[StrictStr,Field(max_length=800)] = ''
    targetText: Annotated[StrictStr,Field(max_length=400)] = ''

    @model_validator(mode='after')
    def consistent(self):
        if len({normalize(n) for n in self.professors})!=len(self.professors):raise ValueError('duplicate professor')
        if self.delivery=='scheduled' and not self.meetings:raise ValueError('scheduled offering needs meetings')
        if self.delivery!='scheduled' and self.meetings:raise ValueError('non-scheduled delivery cannot claim fixed meetings')
        for i,a in enumerate(self.meetings):
            if any(a.day==b.day and a.start<b.end and b.start<a.end for b in self.meetings[i+1:]):
                raise ValueError('overlapping meetings inside one offering')
        return self


class Course(Contract):
    id: Identifier
    code: Identifier
    name: Name
    category: Annotated[StrictStr,Field(min_length=1,max_length=40),AfterValidator(nonblank)]
    credits: Credits
    description: Annotated[StrictStr,Field(max_length=1000)] = ''
    department: Annotated[StrictStr,Field(max_length=200)] = ''
    sections: Annotated[list[Offering],Field(min_length=1,max_length=30)]


class CatalogEnvelope(Contract):
    schemaVersion: Literal['ssu-catalog-v1']
    term: Term
    provenance: Provenance
    courses: Annotated[list[Course],Field(min_length=1,max_length=500)]

    @model_validator(mode='after')
    def unique(self):
        if self.provenance.kind!='synthetic' and not self.provenance.rightsConfirmed:
            raise ValueError('source rights must be confirmed before processing non-synthetic data')
        if self.provenance.capturedAt.tzinfo is None:raise ValueError('capture time needs timezone')
        for items in ([c.id for c in self.courses],[c.code for c in self.courses],
                      [s.id for c in self.courses for s in c.sections]):
            if len(items)!=len(set(items)):raise ValueError('duplicate course code or ID or offering ID')
        if sum(len(c.sections) for c in self.courses)>5000:raise ValueError('too many offerings')
        return self


class ReviewReference(Contract):
    id: Annotated[Identifier,Field(max_length=64)]
    courseCode: Identifier | None = None
    courseName: Name | None = None
    professors: Annotated[list[Name],Field(min_length=1,max_length=6)]
    term: Term | None = None
    sectionId: Identifier | None = None
    # Raw text, author identifiers and credentials do not belong in mapping metadata.

    @model_validator(mode='after')
    def has_course(self):
        if not self.courseCode and not self.courseName:raise ValueError('course identifier required')
        if len({normalize(n) for n in self.professors})!=len(self.professors):raise ValueError('duplicate professor')
        return self


def normalize(value):
    return ' '.join(unicodedata.normalize('NFKC',value).split()).casefold()


def parse_catalog(raw):
    """JSON validation preserves datetime parsing while forbidding coercion of numeric strings/bools."""
    if not isinstance(raw,(str,bytes)) or len(raw.encode() if isinstance(raw,str) else raw)>2_000_000:
        raise ValueError('catalog JSON must be at most 2 MB')
    def no_duplicates(pairs):
        result={}
        for key,value in pairs:
            if key in result:raise ValueError('duplicate JSON field')
            result[key]=value
        return result
    try:
        json.loads(raw,object_pairs_hook=no_duplicates)
    except RecursionError as error:
        raise ValueError('JSON nesting is too deep') from error
    return CatalogEnvelope.model_validate_json(raw)


def fingerprint(catalog):
    value=catalog.model_dump(mode='json')
    return sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def preview(catalog):
    """Useful diagnostics, never an API import or a source-authentication result."""
    blockers=[]
    for c in catalog.courses:
        for s in c.sections:
            reasons=[]
            if s.eligibility.status!='eligible':reasons.append('eligibility-'+s.eligibility.status)
            if s.delivery!='scheduled':reasons.append('unsupported-delivery-'+s.delivery)
            if any(m.day>4 or m.start<START_MINUTE or m.end>END_MINUTE for m in s.meetings):reasons.append('outside-current-grid')
            if reasons:blockers.append({'courseId':c.id,'sectionId':s.id,'reasons':reasons})
    return {'schemaVersion':catalog.schemaVersion,'fingerprint':fingerprint(catalog),'term':catalog.term.model_dump(),
            'courseCount':len(catalog.courses),'sectionCount':sum(len(c.sections) for c in catalog.courses),
            'source':catalog.provenance.kind,'sourceVerified':False,'catalogConnected':False,'academicConnected':False,
            'blockers':blockers,'warning':'입력 규격 검사만 수행. API/DB 연결·학교 수강 가능 여부 검증 아님.'}


def map_review(catalog, reference):
    """Conservative exact matching; ambiguous/historical references require human confirmation."""
    ref=ReviewReference.model_validate(reference)
    if ref.term is None:return {'id':ref.id,'status':'needs-term','sectionIds':[]}
    if ref.term!=catalog.term:return {'id':ref.id,'status':'historical-term','sectionIds':[]}
    courses=[c for c in catalog.courses if c.code==ref.courseCode] if ref.courseCode else [c for c in catalog.courses if normalize(c.name)==normalize(ref.courseName)]
    if not courses:return {'id':ref.id,'status':'unmatched','sectionIds':[]}
    if ref.courseName and any(normalize(c.name)!=normalize(ref.courseName) for c in courses):
        return {'id':ref.id,'status':'identifier-conflict','sectionIds':[]}
    names={normalize(n) for n in ref.professors}
    options=[s.id for c in courses for s in c.sections if {normalize(n) for n in s.professors}==names
             and (ref.sectionId is None or ref.sectionId==s.id)]
    status='matched' if len(options)==1 else 'ambiguous' if options else 'unmatched'
    return {'id':ref.id,'status':status,'sectionIds':options,'sourceVerified':False}
