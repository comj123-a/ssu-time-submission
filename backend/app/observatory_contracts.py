"""Portable observation records are data, never trusted verification claims."""
from typing import Annotated,Literal
from pydantic import BaseModel,ConfigDict,Field,StrictInt,StrictStr,StrictBool,model_validator
from .data_contracts import Term

Text=Annotated[StrictStr,Field(max_length=2000)]
Short=Annotated[StrictStr,Field(min_length=1,max_length=1000)]
Number=Annotated[float,Field(ge=0,allow_inf_nan=False,strict=True)]
Count=Annotated[StrictInt,Field(ge=0,le=1_000_000_000)]


class Record(BaseModel):model_config=ConfigDict(extra='forbid',strict=True)
class Meeting(Record):
    day:Annotated[StrictInt,Field(ge=0,le=4)]
    start:Annotated[StrictInt,Field(ge=0,le=1440)]
    end:Annotated[StrictInt,Field(ge=0,le=1440)]
class ReceiptSection(Record):
    id:Short
    courseId:Short
    courseName:Short
    professor:Text
    division:Text|None
    meetings:Annotated[list[Meeting],Field(max_length=30)]
class ReceiptPlan(Record):
    id:Short
    title:Short
    score:Number
    credits:Number
    metrics:dict
    sections:Annotated[list[ReceiptSection],Field(min_length=1,max_length=10)]
class Receipt(Record):
    versions:dict
    reviewVersion:Text|None
    request:dict
    plans:Annotated[list[ReceiptPlan],Field(min_length=1,max_length=3)]
    imported:StrictBool=False
class Timing(Record):
    requiredCount:Annotated[StrictInt,Field(ge=1,le=10)]
    status:Literal['error','complete','infeasible','limited']
    cacheHit:StrictBool
    responseMs:Number
    errorCode:Text|None=None
    searchMs:Number|None=None
    preparationMs:Number|None=None
    totalMs:Number|None=None
    cacheLookupMs:Number|None=None
    engine:Text|None=None
    candidateCount:Count|None=None
    nodes:Count|None=None
    plans:Annotated[StrictInt,Field(ge=0,le=3)]|None=None
class Hotspot(Record):
    function:Short
    calls:Count
    selfMs:Number
    cumulativeMs:Number
class BenchCase(Record):
    scenario:Short
    requestedSolver:Literal['legacy','ortools']
    engine:Short
    status:Literal['complete','infeasible','limited']
    elapsedMs:Number
    engineMs:Number|None
    courseCount:Count
    sectionCount:Count
    requiredCount:Count
    plans:Annotated[StrictInt,Field(ge=0,le=3)]
    nodes:Count
    candidateCount:Count
    candidatePoolLimited:StrictBool
    rankingComplete:StrictBool
    correctnessChecked:StrictBool
    profiled:StrictBool
    hotspots:Annotated[list[Hotspot],Field(max_length=8)]
class Concurrency(Record):
    requests:Literal[4]
    wallMs:Number
    results:Annotated[list[BenchCase],Field(min_length=4,max_length=4)]
class Cache(Record):
    requests:Literal[30]
    meanLookupMs:Number
    ownerIsolationChecked:StrictBool
class Benchmark(Record):
    suite:Literal['authored-load-v1']
    synthetic:Literal[True]
    createdAt:Short
    ortoolsAvailable:StrictBool
    solverPreparationMs:Number
    durationMs:Number
    cases:Annotated[list[BenchCase],Field(min_length=4,max_length=8)]
    concurrency:Concurrency
    cache:Cache
    notice:Text
class Entry(Record):
    id:Short
    courseId:Short
    courseName:Short
    credits:Number
    category:Short
    professors:Annotated[list[Short],Field(max_length=20)]|None
    division:Text|None
    meetings:Annotated[list[Meeting],Field(max_length=30)]|None
    scheduleText:Text|None
    targetText:Text|None
    delivery:Text|None
    scopes:Annotated[list[Short],Field(max_length=20)]
class Change(Record):
    kind:Literal['changed','added','removed','scope-added','scope-removed']
    id:Short
    fields:Annotated[list[Short],Field(max_length=9)]
    before:Entry|None
    after:Entry|None
    @model_validator(mode='after')
    def references(self):
        if not self.before and not self.after or any(e.id!=self.id for e in (self.before,self.after) if e):raise ValueError('change identity mismatch')
        return self
class CatalogChange(Record):
    kind:Literal['initial','term-changed','updated']
    oldVersion:Short|None
    newVersion:Short
    oldTerm:Term|None
    newTerm:Term
    counts:dict[str,Count]
    changes:Annotated[list[Change],Field(max_length=3000)]
    fields:dict[str,Short]
    notice:Text
    @model_validator(mode='after')
    def counts_match(self):
        expected={k:sum(c.kind==k for c in self.changes) for k in ('changed','added','removed','scope-added','scope-removed')}
        if self.counts!=expected:raise ValueError('change count mismatch')
        return self


def validate_record(table,value):
    {'recommendation_receipts':Receipt,'recommendation_timings':Timing,'benchmark_runs':Benchmark,'catalog_changes':CatalogChange}[table].model_validate(value)
