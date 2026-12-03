"""Loopback demo API, SQLite persistence and honest integration states."""
from functools import lru_cache,partial
from copy import deepcopy
from hashlib import sha256
import os
from pathlib import Path
import secrets
import sqlite3
from threading import Lock
from time import perf_counter as monotonic
from typing import Literal
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, SecretStr, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware
from .academic import AcademicBusy, AcademicUnavailable, academic_status, fetch_academic, login_gate, LoginGate
from .engine import RecommendationError, recommend, validate
from .sample_data import DEFAULT_COURSES, FEATURES, SNAPSHOT
from .sample_reviews import sample_reviews
from .reviews import analyze_reviews, analysis_fingerprint, apply_profiles, validate_reviews
from .review_embeddings import EmbeddingUnavailable, embedding_status, get_embedder, model_revision, analysis_revision, clear_vector_cache
from .storage import COOKIE, SESSION_SECONDS, Store, SaveConflict, save_hash, without_review_text
from .request_limits import BoundedJSONMiddleware
from .course_lookup import CatalogUnavailable, lookup_gate, search_courses
from .review_mapping import MappingRequest, MappingInvalid, mapping_gate, example_input, prepare_mapping
from .journey import recommend_journey, validate_journey, automatic_elective_sections
from .app_meta import APP_VERSION, BUILD_ID, PROJECT_ID
from .journey_cache import JourneyCache, cache_fingerprint
from .journey_actions import suggest_recovery, replace_elective
from .prepared_data import PreparedStore
from .school_catalog import SchoolStore, current_term, major_catalog_stale
from .academic_constraints import academic_warnings, course_code, grade_lookup_status
from .academic_planning import AcademicPlanningStore
from .school_reviews import SchoolReviewStore
from .synthetic_review_demo import (
    RECORDING_VECTOR_FIXTURE, context as synthetic_review_context,
    validate_database as validate_synthetic_database,
)
from .review_vectors import ReviewVectorStore, VectorSearchUnavailable
from .review_reranker import reranker_status, clear_reranker_cache
from .review_pilot import ReviewPilotStore, validate_database as validate_review_pilot_database
from .review_audit import ReviewAuditStore, AuditConflict, review_version, reviewed_evidence
from .local_school_reviews import LocalSchoolReviews
from .review_jobs import jobs_for_path
from .review_evaluation import EvaluationStore, EvaluationConflict
from .user_backup import UserBackup, BackupConflict, MAX_BYTES as BACKUP_MAX_BYTES
from .recommendation_observatory import Observatory, FeedbackConflict
from .recommendation_benchmark import perform_benchmark
from .catalog_changes import CatalogChanges

app = FastAPI(title="SSU-Time local demo", version=APP_VERSION)
app.add_middleware(BoundedJSONMiddleware, path_limits={'/api/journey/backup/preview': BACKUP_MAX_BYTES + 100})
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]", "testserver"])
analysis_lock = Lock()
journey_gate = LoginGate(limit=20, window=60)
school_gate = LoginGate(limit=12, window=60)
evidence_gate = LoginGate(limit=30, window=60)
action_gate = LoginGate(limit=10, window=60)
journey_cache = JourneyCache()

@app.exception_handler(RequestValidationError)
async def invalid_request(request, error):
    # Pydantic's default error response can echo raw password inputs.
    return JSONResponse(status_code=422, content={"detail": {"message": "입력 형식·길이·필수 항목을 확인해 주세요.", "code": "invalid_schema"}})

@app.exception_handler(sqlite3.Error)
async def storage_failure(request, error):
    # Never expose SQL, a private filesystem path, or values from a failed query.
    busy = ((getattr(error, "sqlite_errorcode", 0) or 0) & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    return JSONResponse(status_code=503, headers={"Retry-After": "1"} if busy else {},
        content={"detail": {"code": "storage_busy" if busy else "storage_unavailable",
            "message": "저장소가 사용 중이에요. 잠시 후 다시 시도해 주세요." if busy
                else "저장소를 읽거나 저장하지 못했어요. 데이터는 자동 초기화하지 않습니다. check.cmd로 확인해 주세요."}})

@lru_cache(maxsize=4)
def database(path):
    return Store(path)

def store():
    path = os.environ.get("SSU_DATABASE_PATH")
    if os.environ.get('SSU_PRIVATE_REVIEW_PILOT') == '1':
        try:
            if not path or os.environ.get('SSU_ENABLE_USAINT') == '1' or os.environ.get('SSU_SYNTHETIC_REVIEW_DEMO') == '1':
                raise ValueError('private pilot isolation required')
            validate_review_pilot_database(path)
        except ValueError:
            raise problem('개인 강의평 검수는 학교 연결을 끈 별도 검수 DB로 실행해야 해요.', 'private_pilot_isolation', 503) from None
    if os.environ.get('SSU_SYNTHETIC_REVIEW_DEMO') == '1':
        if not path:
            raise problem('가상 강의평 검증은 별도 DB로 실행해야 해요.', 'synthetic_database_required', 503)
        try:
            validate_synthetic_database(path)
        except ValueError:
            raise problem('가상 강의평 검증은 별도 DB로 실행해야 해요.', 'synthetic_database_required', 503) from None
    return database(path)

def problem(message, code="invalid_input", status=422):
    return HTTPException(status_code=status, detail={"message": message, "code": code})

def session_cookie():
    # HTTP cookies are host/path scoped, NOT port scoped. Keep the isolated demo separate.
    if os.environ.get('SSU_PRIVATE_REVIEW_PILOT') == '1': return COOKIE + '_review_pilot'
    if (os.environ.get('SSU_SYNTHETIC_REVIEW_DEMO') == '1'
            and os.environ.get('SSU_SYNTHETIC_REVIEW_FIXTURE') == RECORDING_VECTOR_FIXTURE):
        return COOKIE + '_recording_vector'
    return COOKIE + '_synthetic' if os.environ.get('SSU_SYNTHETIC_REVIEW_DEMO') == '1' else COOKIE

@app.middleware("http")
async def local_security(request, call_next):
    if os.environ.get('SSU_PRIVATE_REVIEW_PILOT') == '1' and request.url.path.startswith('/api/'):
        permitted = (request.url.path == '/api/health' or request.url.path.startswith('/api/auth/')
                     or request.url.path.startswith('/api/journey/') or request.url.path.startswith('/api/plans/')
                     or request.url.path == '/api/account')
        if not permitted:
            return secure_headers(request, JSONResponse(status_code=403,content={'detail':{'code':'private_pilot_only','message':'개인 강의평 검수 전용 경로를 이용해 주세요.'}}))
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if request.headers.get("sec-fetch-site") == "cross-site":
            return secure_headers(request, Response(status_code=403))
        origin = request.headers.get("origin")
        if origin and origin != str(request.base_url).rstrip("/"):
            return secure_headers(request, Response(status_code=403))
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return secure_headers(request, Response(status_code=415))
    response = await call_next(request)
    return secure_headers(request, response)

def secure_headers(request, response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response

def user(request: Request):
    current = store().session(request.cookies.get(session_cookie()))
    if not current:
        raise problem("예제 체험 또는 학교 로그인이 필요합니다.", "login_required", 401)
    return current

def csrf(request: Request, current=Depends(user)):
    expected = sha256((request.cookies.get(session_cookie(), "") + ":csrf").encode()).hexdigest()
    if not secrets.compare_digest(expected, request.headers.get("x-ssu-csrf", "")):
        raise problem("세션을 새로 확인하고 다시 시도해 주세요.", "csrf_required", 403)
    return current

class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

class ReviewInput(StrictModel):
    id: StrictStr = Field(min_length=1, max_length=64)
    sectionId: StrictStr = Field(min_length=1, max_length=64)
    text: StrictStr = Field(min_length=1, max_length=2000)

class ReviewRequest(StrictModel):
    dataSource: Literal["sample-values", "sample-reviews", "provided-reviews", "stored-reviews"] = "sample-reviews"
    analyzer: Literal["rules", "sbert-hybrid"] = "rules"
    reviews: list[ReviewInput] = Field(default_factory=list, max_length=100)
    rightsConfirmed: StrictBool = False
    batchId: StrictStr | None = Field(default=None, pattern="^[a-f0-9]{32}$")

class RecommendationRequest(ReviewRequest):
    courseIds: list[StrictStr] = Field(min_length=1, max_length=10)
    pins: dict[str, str] = Field(default_factory=dict, max_length=10)
    preferences: dict = Field(default_factory=dict)
    dataSource: Literal["sample-values", "sample-reviews", "provided-reviews", "stored-reviews"] = "sample-values"

class SaveBatchRequest(ReviewRequest):
    storageConsent: StrictBool = False
    requestId: StrictStr | None = Field(default=None, pattern="^[a-f0-9]{32}$")

class GeneralOptions(StrictModel):
    autoAdd: StrictBool = False
    keywords: StrictStr = Field(default="", max_length=100)
    priorityCategory: Literal["any", "교양필수", "교양선택"] = "any"
    excludedCourseIds: list[StrictStr] = Field(default_factory=list, max_length=30)
    fields: list[StrictStr] = Field(default_factory=list, max_length=3)

    @model_validator(mode='after')
    def valid_fields(self):
        if len(self.fields) != len(set(self.fields)) or any(not f.strip() or len(f) > 200 for f in self.fields):
            raise ValueError('invalid elective fields')
        return self

class JourneyRequest(StrictModel):
    courseIds: list[StrictStr] = Field(min_length=1, max_length=10)
    pins: dict[str, StrictStr] = Field(default_factory=dict, max_length=10)
    preferences: dict = Field(default_factory=dict)
    goalCredits: StrictInt = Field(ge=1, le=30)
    distribution: Literal["compact", "spread", "any"] = "any"
    general: GeneralOptions = Field(default_factory=GeneralOptions)
    analyzer: Literal["rules", "sbert-hybrid"] = "rules"

class SavePlanRequest(StrictModel):
    requestId: StrictStr | None = Field(default=None, pattern="^[a-f0-9]{32}$")
    request: RecommendationRequest
    planId: StrictStr = Field(min_length=1, max_length=1000)
    name: StrictStr = Field(min_length=1, max_length=50)

class SaveJourneyRequest(StrictModel):
    requestId: StrictStr = Field(pattern='^[a-f0-9]{32}$')
    request: JourneyRequest
    planId: StrictStr = Field(min_length=1, max_length=1000)
    name: StrictStr = Field(min_length=1, max_length=50)
    dataVersion: StrictStr = Field(min_length=1, max_length=100)
    analysisId: StrictStr | None = Field(default=None, pattern='^[a-f0-9]{64}$')
    policyVersion: StrictStr | None = Field(default=None, pattern='^[a-f0-9]{64}$')
    reviewVersion: StrictStr | None = Field(default=None, min_length=1, max_length=64)

class ReviewAuditRequest(StrictModel):
    analyzer: Literal['rules','sbert-hybrid'] = 'rules'
    baseVersion: StrictStr = Field(pattern='^[a-f0-9]{64}$')
    expectedRevision: StrictInt = Field(ge=0, le=2_000_000_000)
    sectionId: StrictStr = Field(min_length=1,max_length=64)
    feature: Literal['assignment','teamwork','exam','difficulty','grading','attendance','atmosphere']
    level: Literal['low','medium','high','unknown','automatic']
    reason: StrictStr = Field(default='',max_length=300)
    reviewId: StrictStr | None = Field(default=None,max_length=64)
    quote: StrictStr = Field(default='',max_length=2000)

class JourneyEvidenceRequest(StrictModel):
    request: JourneyRequest
    sectionId: StrictStr = Field(min_length=1, max_length=64)
    dataVersion: StrictStr = Field(min_length=1, max_length=100)
    reviewVersion: StrictStr | None = Field(default=None, min_length=1, max_length=64)
    policyVersion: StrictStr | None = Field(default=None, pattern='^[a-f0-9]{64}$')
    evidenceSource: Literal['search', 'stored'] = 'search'

class JourneyActionRequest(StrictModel):
    request: JourneyRequest
    dataVersion: StrictStr = Field(min_length=1, max_length=100)
    reviewVersion: StrictStr | None = Field(default=None, min_length=1, max_length=64)
    policyVersion: StrictStr | None = Field(default=None, pattern='^[a-f0-9]{64}$')

class ReplaceElectiveRequest(JourneyActionRequest):
    planId: StrictStr = Field(min_length=1, max_length=1000)
    courseId: StrictStr = Field(min_length=1, max_length=80)

class TasteComparisonRequest(JourneyActionRequest):
    planId: StrictStr = Field(min_length=1, max_length=1000)
    feature: Literal['assignment','teamwork','exam','difficulty','grading','attendance','atmosphere']
    value: Literal[0.15,0.5,0.85] | None
    important: StrictBool = False

class TasteUndoRequest(JourneyActionRequest):
    planId: StrictStr = Field(min_length=1,max_length=1000)

class JourneyPreferencesRequest(StrictModel):
    request: JourneyRequest
    dataVersion: StrictStr = Field(min_length=1, max_length=100)

class LocalReviewJobRequest(StrictModel):
    dataVersion: StrictStr = Field(min_length=1,max_length=100)
    sourceIds: list[StrictStr] = Field(min_length=1,max_length=10)

class NameRequest(StrictModel):
    name: StrictStr = Field(min_length=1, max_length=50)

class LoginRequest(StrictModel):
    studentId: StrictStr = Field(pattern="^[0-9]{4,20}$")
    password: SecretStr = Field(min_length=1, max_length=256)

class CatalogSearchRequest(StrictModel):
    year: StrictInt = Field(ge=2000, le=2100)
    semester: Literal["1", "2", "summer", "winter"]
    searchBy: Literal["course", "professor"] = "course"
    query: StrictStr = Field(min_length=2, max_length=80, pattern=r"^[^\x00-\x1f\x7f]+$")

class SchoolTermRequest(StrictModel):
    year: StrictInt = Field(ge=2000, le=2100)
    semester: Literal['1', '2']

class SchoolScopeRequest(SchoolTermRequest):
    scope: Literal['major', 'optional', 'required']
    option: StrictStr | None = Field(default=None, max_length=200)
    storageConsent: StrictBool = False

class SchoolConfirmationRequest(StrictModel):
    dataVersion: StrictStr = Field(pattern='^[a-f0-9]{64}$')
    courseIds: list[StrictStr] = Field(min_length=1, max_length=200)
    maxCredits: StrictInt = Field(ge=1, le=30)
    consent: StrictBool = False
    retakesReviewed: StrictBool = False

class GeneralPreparationRequest(StrictModel):
    keywords: StrictStr = Field(default='', max_length=100)
    courseIds: list[StrictStr] | None = Field(default=None, min_length=1, max_length=200)
    goalCredits: StrictInt | None = Field(default=None, ge=1, le=30)
    fields: list[StrictStr] = Field(default_factory=list, max_length=3)

    @model_validator(mode='after')
    def selection_pair(self):
        if (self.courseIds is None) != (self.goalCredits is None):
            raise ValueError('selection and goal must be supplied together')
        if len(self.fields) != len(set(self.fields)) or any(not f.strip() or len(f) > 200 for f in self.fields):
            raise ValueError('invalid elective fields')
        return self

class RequiredPreparationRequest(StrictModel):
    option: StrictStr = Field(min_length=1, max_length=200)

class AcademicLimitRequest(StrictModel):
    maxCredits: StrictInt | None = Field(default=None, ge=1, le=30)
    confirmed: StrictBool = False

class MajorPreparationRequest(StrictModel):
    year: StrictInt | None = Field(default=None,ge=2000,le=2100)
    semester: Literal['1','2'] | None = None
    refresh: StrictBool = False

    @model_validator(mode='after')
    def paired(self):
        if (self.year is None)!=(self.semester is None):raise ValueError('year and term required together')
        return self

class SubjectSearchRequest(StrictModel):
    query: StrictStr = Field(min_length=2,max_length=80)

    @model_validator(mode='after')
    def nonblank(self):
        if len(self.query.strip())<2:raise ValueError('nonblank course name required')
        return self

@app.post('/api/journey/search-subjects')
def subject_search(body: SubjectSearchRequest, current=Depends(csrf)):
    school_user(current)
    try:
        with school_gate.attempt():
            return SchoolStore(store()).search_subject(current,body.query)
    except AcademicBusy:
        raise problem('검색 중이에요. 잠시 후 다시 시도해 주세요.','catalog_busy',429) from None
    except (CatalogUnavailable,ValueError):
        raise problem('이 학기의 과목을 찾지 못했어요. 과목 이름을 더 입력하거나 다시 시도해 주세요.','subject_search_failed',503) from None

@app.post('/api/journey/academic-limit')
def academic_limit(body: AcademicLimitRequest, current=Depends(csrf)):
    school_user(current)
    try:
        reviewed = PreparedStore(store()).context(current)
    except ValueError:
        reviewed = None
    if reviewed:
        raise problem('검수된 개인 조건의 학점 한도를 사용 중이에요. 해당 조건에서 수정해 주세요.',
                      'reviewed_policy_limit',409)
    if body.maxCredits is not None and not body.confirmed:
        raise problem('학교에서 확인한 수강 한도만 입력해 주세요.','confirmation_required',422)
    data=SchoolStore(store()).candidates(current)
    if not data:
        raise problem('현재 학기의 과목을 먼저 준비해 주세요.','catalog_required',409)
    try:
        limit=AcademicPlanningStore(store()).set_limit(current,data['term'],body.maxCredits)
    except ValueError:
        raise problem('조회된 학교 한도는 임의로 변경할 수 없어요.','invalid_credit_limit',422) from None
    return {'ok':True,'limit':limit,'eligibilityVerifiedBySchool':False}


@app.post('/api/journey/elective-options')
def elective_options(body: StrictModel, current=Depends(csrf)):
    school_user(current)
    try:
        with school_gate.attempt():
            return SchoolStore(store()).elective_options(current)
    except AcademicBusy:
        raise problem('분야를 불러오는 중이에요. 잠시 후 다시 시도해 주세요.', 'catalog_busy', 429) from None
    except (CatalogUnavailable, ValueError):
        raise problem('교양선택 분야를 불러오지 못했어요. 다시 시도해 주세요.', 'catalog_unavailable', 503) from None


@app.post('/api/journey/search-electives')
def elective_search(body: SubjectSearchRequest, current=Depends(csrf)):
    school_user(current)
    try:
        with school_gate.attempt():
            return SchoolStore(store()).search_elective(current, body.query)
    except AcademicBusy:
        raise problem('검색 중이에요. 잠시 후 다시 시도해 주세요.', 'catalog_busy', 429) from None
    except (CatalogUnavailable, ValueError):
        raise problem('교양선택을 찾지 못했어요. 과목 이름을 더 입력하거나 다시 시도해 주세요.', 'elective_search_failed', 503) from None

@app.post('/api/journey/prepare-major')
def prepare_major(body: MajorPreparationRequest, current=Depends(csrf)):
    school_user(current)
    try:
        with school_gate.attempt():
            service=SchoolStore(store());before=service.candidates(current)
            data = service.prepare_major(current,year=body.year,term=body.semester,refresh=body.refresh)
        return {'ok':True,'dataVersion':data['version'],'changeSummary':data.get('changeSummary') if not before or before['version']!=data['version'] else None}
    except AcademicBusy:
        raise problem('과목을 준비 중이에요. 잠시 후 다시 시도해 주세요.', 'catalog_busy',429) from None
    except (CatalogUnavailable, ValueError):
        raise problem('전공 과목을 불러오지 못했어요. 다시 시도해 주세요.', 'catalog_unavailable',503) from None

@app.post('/api/journey/prepare-general')
def prepare_general(body: GeneralPreparationRequest, current=Depends(csrf)):
    school_user(current)
    try:
        with school_gate.attempt():
            data = SchoolStore(store()).prepare_general(current, body.keywords,
                course_ids=body.courseIds, goal_credits=body.goalCredits, fields=body.fields)
        return {'ok':True,'dataVersion':data['version']}
    except AcademicBusy:
        raise problem('교양을 준비 중이에요. 잠시 후 다시 시도해 주세요.', 'catalog_busy',429) from None
    except (CatalogUnavailable, ValueError):
        raise problem('교양을 불러오지 못했어요. 다시 시도하거나 교양 추가를 꺼 주세요.', 'catalog_unavailable',503) from None

@app.post('/api/journey/prepare-required')
def prepare_required(body: RequiredPreparationRequest, current=Depends(csrf)):
    school_user(current)
    try:
        with school_gate.attempt():
            data = SchoolStore(store()).prepare_required(current, body.option)
        return {'ok':True, 'dataVersion':data['version']}
    except AcademicBusy:
        raise problem('교양필수를 준비 중이에요. 잠시 후 다시 시도해 주세요.', 'catalog_busy',429) from None
    except (CatalogUnavailable, ValueError):
        raise problem('교양필수를 불러오지 못했어요. 분야를 확인하고 다시 시도해 주세요.', 'catalog_unavailable',503) from None

def school_user(current):
    if current['mode'] != 'usaint':
        raise problem('학교 로그인 후 사용할 수 있습니다.', 'school_login_required', 403)

@app.post('/api/journey/school/options')
def school_options(body: SchoolTermRequest, current=Depends(csrf)):
    school_user(current)
    try:
        with school_gate.attempt():
            return SchoolStore(store()).options(current, body.year, body.semester)
    except AcademicBusy:
        raise problem('학교 조회 중이거나 요청이 많습니다. 잠시 후 다시 시도해 주세요.', 'catalog_busy', 429) from None
    except CatalogUnavailable as error:
        raise problem(str(error), 'catalog_unavailable', 503) from None

@app.post('/api/journey/school/load')
def school_load(body: SchoolScopeRequest, current=Depends(csrf)):
    school_user(current)
    if not body.storageConsent:
        raise problem('조회한 강의 정보를 이 PC에 저장하는 데 동의해 주세요.', 'storage_consent_required')
    try:
        with school_gate.attempt():
            data = SchoolStore(store()).load(current, body.year, body.semester, body.scope, body.option)
        return {'ok': True, 'dataVersion': data['version'], 'courseCount': len(data['courses']),
                'excludedCount': len(data['excluded']), 'limited': data['limited']}
    except AcademicBusy:
        raise problem('학교 조회 중이거나 요청이 많습니다. 잠시 후 다시 시도해 주세요.', 'catalog_busy', 429) from None
    except CatalogUnavailable as error:
        raise problem(str(error), 'catalog_unavailable', 503) from None
    except ValueError as error:
        raise problem(str(error)) from None

@app.post('/api/journey/school/confirm')
def school_confirm(body: SchoolConfirmationRequest, current=Depends(csrf)):
    school_user(current)
    try:
        SchoolStore(store()).confirm(current, body.dataVersion, body.courseIds, body.maxCredits,
            consent=body.consent, retakes=body.retakesReviewed)
        return {'ok': True, 'planningOnly': True, 'eligibilityVerifiedBySchool': False}
    except ValueError as error:
        raise problem(str(error)) from None

@app.post("/api/catalog/search")
def catalog_search(body: CatalogSearchRequest):
    if len(body.query.strip()) < 2:
        raise problem("검색어를 두 글자 이상 입력해 주세요.")
    try:
        with lookup_gate.attempt():
            return search_courses(body.year, body.semester, body.searchBy, body.query)
    except AcademicBusy:
        raise HTTPException(status_code=429, detail={"code":"catalog_busy", "message":"강의 조회 중이거나 요청이 많습니다. 잠시 후 다시 시도해 주세요."}, headers={"Retry-After":"60"}) from None
    except CatalogUnavailable as error:
        raise problem(str(error), "catalog_unavailable", 503) from None
    except ValueError:
        raise problem("검색 조건 형식을 확인해 주세요.") from None

@app.get("/api/review-mapping/example")
def mapping_example():
    try:
        return example_input()
    except OSError:
        raise problem("가상 입력 예제 파일을 읽지 못했습니다.", "mapping_example_unavailable", 503) from None

@app.post("/api/review-mapping/preview")
def mapping_preview(body: MappingRequest):
    try:
        with mapping_gate.attempt():
            return prepare_mapping(body)
    except AcademicBusy:
        raise HTTPException(status_code=429, detail={"code":"mapping_busy", "message":"연결 검사 중이거나 요청이 많습니다. 잠시 후 다시 시도해 주세요."}, headers={"Retry-After":"60"}) from None
    except MappingInvalid as error:
        raise problem(str(error), "invalid_mapping") from None

def handle_error(error):
    if isinstance(error, SaveConflict):
        return problem(str(error), "save_request_conflict", 409)
    if isinstance(error, EmbeddingUnavailable):
        return problem(str(error), "embedding_unavailable", 503)
    if isinstance(error, RecommendationError):
        return problem(str(error), error.code)
    return problem(str(error))

def sample_analysis(analyzer, catalog):
    reviews, _ = validate_reviews(sample_reviews(), catalog)
    if analyzer == "sbert-hybrid":
        status=embedding_status()
        if not status.get('analysisReady',status['ready']):
            raise EmbeddingUnavailable("임베딩·문맥 분석 모델이 준비되지 않았어요. 선택한 모델의 설치와 실행 설정을 확인해 주세요. 규칙 분석으로 자동 전환하지 않습니다.")
    revision = analysis_revision() if analyzer == "sbert-hybrid" else None
    fingerprint = analysis_fingerprint(reviews, analyzer, "synthetic", revision)
    with analysis_lock:
        cached = store().find_sample_batch(analyzer, fingerprint)
        if cached:
            return cached
        embedder = get_embedder() if analyzer == "sbert-hybrid" else None
        analysis = analyze_reviews(reviews, catalog, analyzer=analyzer, source="synthetic", embedder=embedder)
        vectors = embedder.encode([r["text"] for r in reviews]) if embedder else []
        analysis["meta"].update({"vectorCount": len(vectors), "vectorDimension": len(vectors[0]) if vectors else None})
        saved = store().save_batch(reviews, analysis, vectors=vectors, revision=revision or "none")
        saved["meta"]["cached"] = False
        return saved

def dataset(body: ReviewRequest, current=None):
    catalog = store().catalog()
    if body.dataSource != "provided-reviews" and body.reviews:
        raise RecommendationError("직접 입력한 강의평은 직접 입력 모드에서만 사용해요.")
    if body.batchId and body.dataSource != "stored-reviews":
        raise RecommendationError("저장 분석 ID는 저장 분석 모드에서만 사용해요.")
    if body.dataSource == "sample-values":
        if body.analyzer != "rules":
            raise RecommendationError("수동 설정값 모드는 SBERT 분석 결과가 아니에요.")
        return catalog, None
    if body.dataSource == "stored-reviews":
        if not current:
            raise problem("저장한 분석을 사용하려면 로그인하세요.", "login_required", 401)
        analysis = store().batch(body.batchId, current["id"])
        if not analysis:
            raise problem("저장 분석을 찾을 수 없어요. 삭제되었거나 다른 사용자의 분석입니다.", "batch_not_found", 404)
        if body.analyzer != analysis["meta"]["analyzer"]:
            raise RecommendationError("저장 분석의 분석 방식과 요청이 달라요.")
    elif body.dataSource == "provided-reviews":
        if not body.rightsConfirmed:
            raise RecommendationError("작성·제공 권한을 확인한 강의평만 분석해 주세요.", "rights_required")
        if not body.reviews:
            raise RecommendationError("직접 입력한 강의평이 없어요. 분석실에서 입력해 주세요.", "reviews_required")
        analysis = analyze_reviews([r.model_dump() for r in body.reviews], catalog, analyzer=body.analyzer, source="user-provided-unverified")
    else:
        analysis = sample_analysis(body.analyzer, catalog)
    return apply_profiles(catalog, analysis), analysis

def calculate(body, current=None):
    if current and current["mode"] == "usaint":
        raise problem("실제 개설 강의가 아직 연결되지 않았습니다. 학교 학사정보를 가상 강의 목록과 혼합해 추천하지 않습니다.", "real_catalog_required", 409)
    catalog, analysis = dataset(body, current)
    result = recommend(body.model_dump(), catalog, SNAPSHOT["maxCredits"])
    result["meta"]["dataSource"] = body.dataSource
    if analysis:
        result["meta"].update({"featureSource": f"review-{analysis['meta']['analyzer']}",
                              "embeddingsConnected": analysis["meta"]["embeddingsConnected"], "reviewAnalysis": analysis["meta"]})
    return result

@app.get("/api/health")
def health():
    stats = store().stats()
    return {"ok": True, "version": APP_VERSION, "build": BUILD_ID, "project": PROJECT_ID,
            "mode": "sample", "academicConnected": False,
            "embeddingsConnected": stats["embeddings"] > 0, "embeddingSetup": embedding_status(),
            "rerankerSetup": reranker_status(),
            "academicSetup": academic_status(), "storage": {"engine": "sqlite", "persistent": True, **stats}}

@app.get("/api/bootstrap")
def bootstrap():
    return {"catalog": store().catalog(), "snapshot": SNAPSHOT, "features": FEATURES, "defaultCourses": DEFAULT_COURSES,
            "sampleReviews": sample_reviews(), "embeddingSetup": embedding_status(), "academicSetup": academic_status()}

@app.get("/api/auth/me")
def me(request: Request):
    current = store().session(request.cookies.get(session_cookie()))
    extra = {'privateReviewPilot':True} if os.environ.get('SSU_PRIVATE_REVIEW_PILOT') == '1' else {}
    if not current:
        return {"authenticated": False, "academicSetup": academic_status(), **extra}
    return {"authenticated": True, "user": current, "csrf": sha256((request.cookies[session_cookie()] + ":csrf").encode()).hexdigest(), "academicSetup": academic_status(), **extra}

def attach_session(response, token):
    response.set_cookie(session_cookie(), token, httponly=True, samesite="strict", max_age=SESSION_SECONDS, secure=False, path="/")

@app.post("/api/auth/demo")
def demo_login(request: Request, response: Response):
    existing = store().session(request.cookies.get(session_cookie()))
    if existing and existing["mode"] == "sample":
        return {"ok": True, "mode": "sample", "reused": True}
    token, _ = store().create_session(previous_token=request.cookies.get(session_cookie()))
    attach_session(response, token)
    return {"ok": True, "mode": "sample", "academicConnected": False}

@app.post("/api/auth/usaint")
def school_login(body: LoginRequest, request: Request, response: Response):
    if os.environ.get('SSU_PRIVATE_REVIEW_PILOT') == '1':
        body.password = SecretStr('')
        raise problem('개인 강의평 검수에서는 학교 로그인을 사용하지 않아요.', 'private_pilot_only', 403)
    if os.environ.get('SSU_SYNTHETIC_REVIEW_DEMO') == '1':
        body.password = SecretStr('')
        raise problem('가상 강의평 검증에서는 예제 체험을 이용해 주세요.', 'synthetic_demo_only', 403)
    try:
        with login_gate.attempt():
            snapshot = fetch_academic(body.studentId, body.password.get_secret_value())
    except AcademicBusy as error:
        raise HTTPException(status_code=429, detail={"message":str(error),"code":"academic_busy"},
                            headers={"Retry-After":"300"}) from error
    except AcademicUnavailable:
        # Defense in depth: future adapter exceptions may contain upstream/private text.
        raise problem('학교 인증 또는 정보 조회를 완료하지 못했어요. 입력 정보·학교 접속 상태·로컬 연동 설정을 확인해 주세요.',
                      "academic_unavailable", 503) from None
    except Exception:
        raise problem('학교 인증 또는 정보 조회를 완료하지 못했어요. 잠시 후 다시 시도해 주세요.',
                      "academic_unavailable", 503) from None
    finally:
        body.password = SecretStr("")
    # Only after school authentication succeeds. Raw ID/password never enter SQLite.
    token, user_id = store().create_session("usaint", snapshot, request.cookies.get(session_cookie()), transient_student_id=body.studentId)
    attach_session(response, token)
    return {"ok": True, "mode": "usaint", "academicConnected": True, "userId": user_id}

@app.post("/api/auth/logout")
def logout(request: Request, response: Response, current=Depends(csrf)):
    journey_cache.forget((str(store().path.resolve()),current['id']))
    store().logout(request.cookies.get(session_cookie()))
    clear_vector_cache()
    clear_reranker_cache()
    response.delete_cookie(session_cookie(), path="/")
    return {"ok": True}

@app.delete("/api/account")
def delete_account(response: Response, current=Depends(csrf)):
    journey_cache.forget((str(store().path.resolve()),current['id']))
    store().delete_user(current["id"])
    clear_vector_cache()
    clear_reranker_cache()
    response.delete_cookie(session_cookie(), path="/")
    return {"ok": True}

@app.get("/api/academic")
def academic(current=Depends(user)):
    return current["snapshot"]

@app.get("/api/journey/bootstrap")
def journey_bootstrap(current=Depends(user)):
    sample = current["mode"] == "sample"
    context = journey_context(current, required=False)
    catalog = context['catalog'] if context else []
    if not sample: catalog = [c for c in catalog if c['eligible']]
    live_data = None
    if not sample:
        live_views, live_data = SchoolStore(store()).views(current)
        if context is None or context['meta'].get('planningOnly'):
            catalog = live_views
    planning_catalog = {c['id']: c for c in context['catalog']} if context else {}
    snapshot = current['snapshot']
    grades_status = grade_lookup_status(snapshot) if not sample else None
    school_record = None
    if not sample:
        completed = {}
        if grades_status == 'fresh':
            for row in snapshot.get('completedCourses', []):
                if row.get('status') == 'completed' and row.get('name'):
                    completed[course_code(row.get('code')) or row['name']] = row['name']
        school_record = {
            'earnedCredits': (snapshot.get('graduation') or {}).get('completed'),
            'schoolCreditLimit': snapshot.get('maxCredits'),
            'completedCourseNames': sorted(completed.values()) if grades_status == 'fresh' else None,
        }
    return {"mode":current["mode"], 'snapshotFingerprint':save_hash(current['snapshot']),
            "student":{"name":current["snapshot"].get("name"),
            "department":current["snapshot"].get("department"), "grade":current["snapshot"].get("grade"),
            "maxCredits":context['creditLimit'] if context else current["snapshot"].get("maxCredits")},
            'catalogConnected': bool(not sample and (context or live_data)), 'ready':bool(context),
            'dataVersion': context['meta']['dataVersion'] if context else live_data['version'] if live_data else None,
            'analyzer': context['analyzer'] if context else None,
            'sourceVerified':False, 'graduationAreas':context.get('graduationAreas',[]) if context else [],
            'privateReviewPilot':bool(context and context['meta'].get('privateReviewPilot')),
            'reviewPilotNotice':context['meta'].get('warning') if context and context['meta'].get('privateReviewPilot') else None,
            'academicPlanning':context['meta'].get('academicPlanning') if context else None,
            'academicWarnings':academic_warnings(current['snapshot']) if not sample else [],
            'gradeLookupStatus':grades_status, 'schoolRecord':school_record,
            'schoolCatalog': {'enabled': academic_status()['enabled'], 'live': bool(live_data and (not context or context['meta'].get('planningOnly'))),
                  'currentTerm':current_term(), 'termMismatch':bool(live_data and (not context or context['meta'].get('planningOnly')) and live_data['term']!=current_term()),
                  'stale':bool(live_data and (not context or context['meta'].get('planningOnly')) and major_catalog_stale(live_data)),
                'term': live_data['term'] if live_data else None, 'capturedAt': live_data['capturedAt'] if live_data else None,
                'limited': live_data['limited'] if live_data else False, 'excluded': live_data['excluded'] if live_data else [],
                'planningOnly': bool(context and context['meta'].get('planningOnly'))} if not sample else None,
            'academicSummary': SchoolStore.academic_summary(current) if not sample else None,
              "catalog":[{key:c.get(key) for key in ("id","name","code","credits","category","description","eligible","ineligibleReason", "hasGradeRecord","completionStatus", "requiredGroup")}
                       | {'generalFields':planning_catalog.get(c['id'], c).get('generalFields', []),
                          'automaticSectionIds':[s['id'] for s in planning_catalog.get(c['id'], c)['sections'] if s.get('autoEligible', True)],
                          'sectionCount':len(c["sections"]),
                          "sectionIds":[s['id'] for s in c['sections'] if s.get('supported',True) and s.get('targetAssessment') != 'blocked']} for c in catalog],
            "message":context['meta']['warning'] if context and context['meta'].get('privateReviewPilot') else "예제 학생·강의평으로 계산합니다." if sample else context['meta']['warning'] if context else "학교 로그인은 확인했지만 실제 과목 목록·개인 수강 조건의 추천 연결은 준비 중입니다."}

def journey_context(current, *, required=True):
    if os.environ.get('SSU_PRIVATE_REVIEW_PILOT') == '1':
        try:
            return ReviewPilotStore(store()).context(current)
        except (EmbeddingUnavailable, ValueError):
            raise problem('개인 강의평 검수 자료와 별도 DB를 확인해 주세요.', 'private_pilot_unavailable', 503) from None
    if current['mode'] == 'sample':
        if os.environ.get('SSU_SYNTHETIC_REVIEW_DEMO') == '1':
            try:
                return synthetic_review_context(store())
            except (EmbeddingUnavailable, ValueError):
                raise problem('가상 강의평 분석 준비에 실패했어요. 로컬 모델과 별도 DB를 확인해 주세요.',
                              'synthetic_review_unavailable', 503) from None
        return {'catalog':store().catalog(), 'creditLimit':SNAPSHOT['maxCredits'], 'analyzer':'rules',
                'graduationAreas':[], 'meta':{'dataVersion':'synthetic-catalog-v1','sample':True,
                'academicConnected':False,'catalogConnected':False,'analysisId':None,'policyVersion':None}}
    try:
        context = PreparedStore(store()).context(current)
    except ValueError:
        context = None
    if not context:
        context = SchoolStore(store()).planning_context(current)
        if context:
            context = SchoolReviewStore(store()).apply(current, context)
    if context:
        context = LocalSchoolReviews(store()).apply(current, context)
    if not context:
        if required: raise problem('실제 개설 목록과 이 로그인에 맞는 개인 수강 조건 검수가 필요합니다. 예제 과목으로 대체하지 않습니다.', 'real_catalog_required',409)
        return None
    context['analyzer'] = context['meta']['reviewAnalysis']['analyzer'] if context['meta']['reviewAnalysis'] else 'rules'
    warnings = academic_warnings(current['snapshot'])
    context['meta'].update(gradeLookupStatus=grade_lookup_status(current['snapshot']), academicWarnings=warnings)
    if warnings:
        context['meta']['warning'] = ' '.join([*warnings, context['meta'].get('warning') or '수강신청 전 학교 수강 조건을 확인해 주세요.'])
    return context

def review_catalog(context, current, analyzer, *, audited=True):
    review_meta=context['meta'].get('reviewAnalysis')
    connected_analyzer=context.get('analyzer') or (review_meta or {}).get('analyzer') or 'rules'
    if review_meta and review_meta.get('analyzer')=='sbert-hybrid':
        from .reviews import RULES_VERSION
        if (review_meta.get('algorithmVersion')!=RULES_VERSION or
            (review_meta.get('classifierModel') and review_meta.get('analysisRevision')!=analysis_revision())):
            raise RecommendationError('강의평 분석 방식이 업데이트됐어요. 자료를 다시 분석·연결한 뒤 추천해 주세요.')
    if context['meta'].get('syntheticReviewDemo') or context['meta'].get('privateReviewPilot'):
        if analyzer != connected_analyzer:
            raise RecommendationError('현재 검수 자료에 연결된 강의평 분석 방식으로 다시 시도해 주세요.')
        catalog = context['catalog']
    elif current['mode'] == 'sample':
        catalog, analysis = dataset(ReviewRequest(dataSource='sample-reviews', analyzer=analyzer), current)
        context['meta'].update(featureSource='review-'+analyzer,
            embeddingsConnected=analysis['meta']['embeddingsConnected'], reviewAnalysis=analysis['meta'])
    else:
        catalog = context['catalog']
        if analyzer != connected_analyzer: raise RecommendationError('연결된 강의평 분석 방식과 요청이 다릅니다. 화면을 새로 열어 주세요.')
    if audited and context['meta'].get('reviewAnalysis'):
        catalog,review_meta=ReviewAuditStore(store()).apply(current['id'],catalog,context['meta']['reviewAnalysis'])
        context['meta']['reviewAnalysis']=review_meta
    return catalog


def journey_inputs(body, current):
    context = journey_context(current)
    validate_journey(body.model_dump(), context['catalog'], context['creditLimit'])
    catalog=review_catalog(context,current,body.analyzer)
    return context, catalog


def audit_material(current, analyzer):
    context=journey_context(current)
    catalog=review_catalog(context,current,analyzer,audited=False)
    meta=context['meta'].get('reviewAnalysis')
    if not meta: return catalog,None,[]
    kind='prepared' if meta.get('analysisId') else 'batch'
    identifier=meta.get('analysisId') or meta.get('batchId')
    if not identifier: return catalog,None,[]
    rows=ReviewVectorStore(store()).source_rows(kind,identifier,current)
    section_ids={s['id'] for c in catalog for s in c['sections']}
    return catalog,meta,[r for r in rows if r['sectionId'] in section_ids]


def local_jobs():
    return jobs_for_path(str(store().path.resolve()))


class FeedbackInput(StrictModel):
    receiptId: StrictStr = Field(pattern='^[a-f0-9]{64}$')
    planId: StrictStr = Field(min_length=1,max_length=1000)
    expectedRevision: StrictInt = Field(ge=0)
    rating: StrictInt = Field(ge=1,le=5)
    decision: Literal['chosen','considering','rejected']
    reasons: list[Literal['time','gaps','taste','credits','courses','other']] = Field(default_factory=list,max_length=6)
    comment: StrictStr = Field(default='',max_length=300)


@app.get('/api/journey/observatory')
def observatory(current=Depends(user)):
    service=Observatory(store())
    return {'feedback':service.feedback_list(current),'timings':service.timings(current),
        'benchmarks':service.benchmark_history(current),'benchmarkJob':local_jobs().view(current['id'],kind='benchmark'),
        'changes':CatalogChanges(store()).history(current) if current['mode']=='usaint' else [],'school':current['mode']=='usaint'}


@app.get('/api/journey/feedback')
def get_feedback(receiptId: str,planId: str,current=Depends(user)):
    try:return Observatory(store()).feedback(current,receiptId,planId)
    except ValueError as error:raise problem(str(error),'feedback_not_found',404) from None


@app.put('/api/journey/feedback')
def save_feedback(body: FeedbackInput,current=Depends(csrf)):
    try:return Observatory(store()).save_feedback(current,body.model_dump())
    except FeedbackConflict as error:raise problem(str(error),'feedback_changed',409) from None
    except ValueError as error:raise problem(str(error),'feedback_invalid') from None


@app.delete('/api/journey/feedback/{identifier}')
def delete_feedback(identifier: str,body: StrictModel,current=Depends(csrf)):
    if not Observatory(store()).delete_feedback(current,identifier):raise problem('피드백을 찾지 못했어요.','feedback_not_found',404)
    return {'ok':True}


@app.post('/api/journey/benchmark')
def start_benchmark(body: StrictModel,current=Depends(csrf)):
    service=Observatory(store())
    try:return local_jobs().start(current,{'jobKind':'benchmark'},partial(perform_benchmark,service.store))
    except ValueError as error:raise problem(str(error),'job_changed',409) from None


@app.get('/api/journey/benchmark/job')
def benchmark_job(current=Depends(user)):return {'job':local_jobs().view(current['id'],kind='benchmark')}


@app.post('/api/journey/benchmark/{identifier}/cancel')
def cancel_benchmark(identifier: str,body: StrictModel,current=Depends(csrf)):
    if not local_jobs().view(current['id'],identifier,kind='benchmark'):raise problem('성능 측정 작업을 찾지 못했어요.','job_not_found',404)
    try:return local_jobs().cancel(current['id'],identifier)
    except ValueError as error:raise problem(str(error),'job_changed',409) from None


@app.get('/api/journey/catalog-changes/{identifier}')
def catalog_change_report(identifier: str,current=Depends(user)):
    school_user(current)
    try:return CatalogChanges(store()).report(current,identifier)
    except ValueError as error:raise problem(str(error),'change_not_found',404) from None


@app.post('/api/journey/catalog-changes/refresh')
def refresh_catalog_changes(body: StrictModel,current=Depends(csrf)):
    school_user(current)
    try:
        with school_gate.attempt():
            service=SchoolStore(store());before=service.candidates(current);data=service.refresh_loaded(current)
        journey_cache.forget((str(store().path.resolve()),current['id']))
        return {'ok':True,'dataVersion':data['version'],'changeSummary':data.get('changeSummary') if not before or before['version']!=data['version'] else None,
            'message':'저장된 조회 범위를 갱신했어요. 검색으로만 담았던 범위는 다시 확인해 주세요.'}
    except AcademicBusy:raise problem('학교 자료를 조회 중이에요. 잠시 후 다시 시도해 주세요.','catalog_busy',429) from None
    except (ValueError,CatalogUnavailable):raise problem('갱신을 완료하지 못했어요. 기존 목록은 유지되니 학교 조회 상태와 범위를 확인해 주세요.','catalog_refresh_failed',409) from None


class EvaluationInput(StrictModel):
    source: StrictStr = Field(default='authored',max_length=80)


class EvaluationRunInput(EvaluationInput):
    datasetVersion: StrictStr = Field(pattern='^[a-f0-9]{64}$')


class EvaluationReferenceInput(EvaluationInput):
    sourceKey: StrictStr = Field(pattern='^[a-f0-9]{64}$')
    caseId: StrictStr = Field(min_length=1,max_length=80)
    expectedRevision: StrictInt = Field(ge=0)
    labels: dict[str, Literal['low','medium','high','missing','unclear','mixed'] | None] = Field(max_length=7)


class BackupInput(StrictModel):
    archive: dict


class RestoreInput(StrictModel):
    token: StrictStr = Field(pattern='^[a-f0-9]{48}$')


def evaluation_material(current):
    context=journey_context(current,required=False)
    return audit_material(current,context.get('analyzer','rules')) if context else None


def evaluation_dataset(current,source):
    try:return EvaluationStore(store()).dataset(current,source,evaluation_material(current) if source=='current' else None)
    except EvaluationConflict as error:raise problem(str(error),'evaluation_changed',409) from None
    except (EmbeddingUnavailable,RecommendationError) as error:raise handle_error(error) from None
    except ValueError as error:raise problem(str(error),'evaluation_invalid') from None


@app.get('/api/journey/evaluation/sources')
def evaluation_sources(current=Depends(user)):
    # The authored fixture and archived data remain usable even if a current binding is stale.
    try:material=evaluation_material(current)
    except (HTTPException,ValueError,RecommendationError,EmbeddingUnavailable):material=None
    service=EvaluationStore(store())
    return {'sources':service.sources(current,material),'runs':service.runs(current),'job':local_jobs().view(current['id'],kind='evaluation')}


@app.get('/api/journey/evaluation/dataset')
def get_evaluation_dataset(source: str='authored',current=Depends(user)):
    return evaluation_dataset(current,source)


@app.put('/api/journey/evaluation/reference')
def save_evaluation_reference(body: EvaluationReferenceInput,current=Depends(csrf)):
    try:
        value=evaluation_dataset(current,body.source)
        EvaluationStore(store()).reference(current,value,body.model_dump())
        return evaluation_dataset(current,body.source)
    except EvaluationConflict as error:raise problem(str(error),'evaluation_changed',409) from None
    except ValueError as error:raise problem(str(error),'evaluation_invalid') from None


@app.post('/api/journey/evaluation/run')
def start_evaluation(body: EvaluationRunInput,current=Depends(csrf)):
    value=evaluation_dataset(current,body.source)
    if value['version']!=body.datasetVersion:raise problem('검수 기준이 바뀌었어요. 최신 자료를 불러와 주세요.','evaluation_changed',409)
    service=EvaluationStore(store());cached=service.cached(current,value)
    if cached:return {'reportId':cached,'cached':True}
    try:return {'job':local_jobs().start(current,{'jobKind':'evaluation','snapshot':value},service.perform)}
    except ValueError as error:raise problem(str(error),'job_changed',409) from None


@app.get('/api/journey/evaluation/jobs')
def latest_evaluation_job(current=Depends(user)):
    return {'job':local_jobs().view(current['id'],kind='evaluation')}


@app.get('/api/journey/evaluation/jobs/{identifier}')
def evaluation_job(identifier: str,current=Depends(user)):
    value=local_jobs().view(current['id'],identifier,kind='evaluation')
    if not value:raise problem('평가 작업을 찾지 못했어요.','job_not_found',404)
    return value


@app.post('/api/journey/evaluation/jobs/{identifier}/cancel')
def cancel_evaluation(identifier: str,body: StrictModel,current=Depends(csrf)):
    evaluation_job(identifier,current)
    try:return local_jobs().cancel(current['id'],identifier)
    except ValueError as error:raise problem(str(error),'job_changed',409) from None


@app.post('/api/journey/evaluation/jobs/{identifier}/retry')
def retry_evaluation(identifier: str,body: StrictModel,current=Depends(csrf)):
    evaluation_job(identifier,current)
    try:return local_jobs().retry(current,identifier,EvaluationStore(store()).perform)
    except ValueError as error:raise problem(str(error),'job_changed',409) from None


@app.get('/api/journey/evaluation/reports')
def evaluation_reports(current=Depends(user)):return {'runs':EvaluationStore(store()).runs(current)}


@app.get('/api/journey/evaluation/reports/{identifier}')
def evaluation_report(identifier: str,current=Depends(user)):
    try:return EvaluationStore(store()).report(current,identifier)
    except ValueError as error:raise problem(str(error),'report_not_found',404) from None


@app.delete('/api/journey/evaluation/reports/{identifier}')
def delete_evaluation_report(identifier: str,body: StrictModel,current=Depends(csrf)):
    if not EvaluationStore(store()).delete(current,identifier):raise problem('평가 이력을 찾지 못했어요.','report_not_found',404)
    return {'ok':True}


def backup_service():
    if any(os.environ.get(key)=='1' for key in ('SSU_PRIVATE_REVIEW_PILOT','SSU_SYNTHETIC_REVIEW_DEMO')):
        raise problem('기본 웹 서버에서 개인 백업·복원을 이용해 주세요.','backup_main_only',409)
    return UserBackup(store(),worker=local_jobs().token)


@app.get('/api/journey/backup/export')
def export_backup(current=Depends(user)):
    try:return JSONResponse(backup_service().export(current),headers={'Content-Disposition':'attachment; filename="ssu-time-backup.json"'})
    except ValueError as error:raise problem(str(error),'backup_invalid') from None


@app.post('/api/journey/backup/preview')
def preview_backup(body: BackupInput,current=Depends(csrf)):
    try:return backup_service().preview(current,body.archive)
    except BackupConflict as error:raise problem(str(error),'backup_changed',409) from None
    except (ValueError,TypeError,KeyError,OverflowError):raise problem('백업 파일의 형식·자료 연결·보관 한도를 확인해 주세요. 현재 자료는 유지됩니다.','backup_invalid') from None


@app.post('/api/journey/backup/restore')
def restore_backup(body: RestoreInput,current=Depends(csrf)):
    try:
        result=backup_service().commit(current,body.token)
        journey_cache.forget((str(store().path.resolve()),current['id']))
        return result
    except BackupConflict as error:raise problem(str(error),'backup_changed',409) from None
    except (ValueError,TypeError,KeyError,OverflowError):raise problem('복원할 자료를 확인하지 못했어요. 다시 미리보기를 확인해 주세요.','backup_invalid') from None


@app.get('/api/journey/local-reviews')
def local_review_preview(current=Depends(user)):
    school_user(current)
    try:return LocalSchoolReviews(store()).preview(current)
    except ValueError as error:raise problem(str(error),'local_reviews_unavailable',409) from None


@app.post('/api/journey/analysis-jobs')
def start_local_review_job(body: LocalReviewJobRequest,current=Depends(csrf)):
    school_user(current)
    try:
        service=LocalSchoolReviews(store());payload=body.model_dump()
        service.plan(current,payload)
        return local_jobs().start(current,payload,service.perform)
    except ValueError as error:raise problem(str(error),'analysis_job_invalid',409) from None


@app.get('/api/journey/analysis-jobs')
def latest_local_review_job(current=Depends(user)):
    return {'job':local_jobs().view(current['id'],kind='school-reviews')}


@app.get('/api/journey/analysis-jobs/{identifier}')
def local_review_job(identifier: str,current=Depends(user)):
    value=local_jobs().view(current['id'],identifier,kind='school-reviews')
    if not value:raise problem('작업을 찾지 못했어요.','job_not_found',404)
    return value


@app.post('/api/journey/analysis-jobs/{identifier}/cancel')
def cancel_local_review_job(identifier: str,body: StrictModel,current=Depends(csrf)):
    local_review_job(identifier,current)
    try:return local_jobs().cancel(current['id'],identifier)
    except ValueError as error:raise problem(str(error),'job_changed',409) from None


@app.post('/api/journey/analysis-jobs/{identifier}/retry')
def retry_local_review_job(identifier: str,body: StrictModel,current=Depends(csrf)):
    school_user(current)
    local_review_job(identifier,current)
    try:return local_jobs().retry(current,identifier,LocalSchoolReviews(store()).perform)
    except ValueError as error:raise problem(str(error),'job_changed',409) from None


@app.delete('/api/journey/local-reviews')
def unbind_local_reviews(body: StrictModel,current=Depends(csrf)):
    school_user(current)
    try:return LocalSchoolReviews(store()).unbind(current,worker=local_jobs().token)
    except ValueError as error:raise problem(str(error),'job_active',409) from None


def audit_view(current, analyzer):
    catalog,meta,rows=audit_material(current,analyzer)
    if not meta: return {'ready':False,'message':'현재 연결된 강의평 분석이 없어요. 기존 분석이 연결된 상태에서 확인해 주세요.'}
    audits=ReviewAuditStore(store())
    effective,effective_meta=audits.apply(current['id'],catalog,meta)
    automatic={s['id']:s.get('reviewProfile') for c in catalog for s in c['sections']}
    return {'ready':True,'analyzer':analyzer,'state':audits.state(current['id'],meta),
        'reviewVersion':review_version(effective_meta),'labels':FEATURES,
        'sections':[{'id':s['id'],'courseName':c['name'],'professor':s['professor'],'division':s.get('division'),
            'automatic':automatic[s['id']]['featureProfiles'],
            'effective':s['reviewProfile']['featureProfiles']}
            for c in effective for s in c['sections'] if s.get('reviewProfile')],
        'reviews':[{**row,'term':meta.get('reviewMetadata',{}).get(row['id'],{}).get('term')} for row in rows],
        'notice':'현재 로그인 사용자에게만 적용됩니다. 원문과 자동 분석 결과는 보존하며 자동값으로 복원할 수 있어요.'}


@app.get('/api/journey/review-audit')
def get_review_audit(analyzer: Literal['rules','sbert-hybrid']='rules', current=Depends(user)):
    try: return audit_view(current,analyzer)
    except (RecommendationError,EmbeddingUnavailable) as error: raise handle_error(error) from None
    except ValueError: raise problem('연결된 분석 자료를 확인하지 못했어요.','review_audit_unavailable',409) from None


@app.put('/api/journey/review-audit')
def update_review_audit(body: ReviewAuditRequest, current=Depends(csrf)):
    try:
        catalog,meta,rows=audit_material(current,body.analyzer)
        if not meta: raise ValueError('연결된 강의평 분석이 없어요.')
        ReviewAuditStore(store()).change(current['id'],meta,catalog,rows,body.model_dump())
        journey_cache.forget((str(store().path.resolve()),current['id']))
        return audit_view(current,body.analyzer)
    except AuditConflict as error: raise problem(str(error),'review_audit_changed',409) from None
    except (RecommendationError,EmbeddingUnavailable) as error: raise handle_error(error) from None
    except ValueError as error: raise problem(str(error),'invalid_review_audit') from None


def compute_journey(payload, current, inputs, *, validated_plan_id=None, max_seconds=3, max_nodes=80_000):
    started=monotonic()
    context, catalog = inputs
    validate_journey(payload,catalog,context['creditLimit'])
    scope=(str(store().path.resolve()),current['id'])
    fingerprint=cache_fingerprint(payload,catalog,context,BUILD_ID,os.environ.get('SSU_JOURNEY_SOLVER','ortools'))
    if validated_plan_id is None:
        cached=journey_cache.get(scope,fingerprint)
        if cached is not None:
            cached['meta'].update(context['meta'])
            cached['meta']['performance']={'searchMs':0,'cacheLookupMs':round((monotonic()-started)*1000,2),'cacheHit':True}
            cached['meta']['feedbackReceipt']=Observatory(store()).issue(current,payload,cached)
            return cached
    result = recommend_journey(payload, catalog, context['creditLimit'], graduation_areas=context['graduationAreas'],
        graduation_diversity=context.get('graduationDiversity'), validated_plan_id=validated_plan_id,
        max_seconds=max_seconds,max_nodes=max_nodes)
    result['plans'] = [without_review_text(p) for p in result['plans']]
    result['meta'].update(context['meta'])
    if validated_plan_id is None:
        journey_cache.put(scope,fingerprint,result)
    result['meta']['recommendationCache']={'hit':False,'ageMs':0,'ttlSeconds':journey_cache.ttl,
        'bypass':validated_plan_id is not None}
    result['meta']['performance']={'searchMs':round((monotonic()-started)*1000,2),'cacheHit':False}
    if validated_plan_id is None:result['meta']['feedbackReceipt']=Observatory(store()).issue(current,payload,result)
    return result


def calculate_journey(body, current, *, validated_plan_id=None, inputs=None):
    started=monotonic();prepared=inputs or journey_inputs(body,current);prepared_ms=round((monotonic()-started)*1000,2)
    answer=compute_journey(body.model_dump(),current,prepared,validated_plan_id=validated_plan_id)
    answer['meta']['performance'].update(preparationMs=prepared_ms,totalMs=round((monotonic()-started)*1000,2))
    return answer


def action_inputs(body, current):
    inputs=journey_inputs(body.request,current)
    meta=inputs[0]['meta']
    review=meta.get('reviewAnalysis') or {}
    current_review_version=review_version(review)
    if (body.dataVersion!=meta['dataVersion'] or body.policyVersion!=meta.get('policyVersion')
            or body.reviewVersion!=current_review_version):
        raise problem('과목·강의평·개인 조건이 바뀌었어요. 다시 추천한 뒤 사용해 주세요.','catalog_changed',409)
    return inputs


def action_error(error):
    if isinstance(error, AcademicBusy):
        return HTTPException(status_code=429,detail={'code':'journey_action_busy',
            'message':'조건을 계산 중이거나 요청이 많아요. 잠시 후 다시 시도해 주세요.'},headers={'Retry-After':'60'})
    if isinstance(error,RecommendationError) and error.code=='plan_changed':
        return problem(str(error),'plan_changed',409)
    return handle_error(error)


@app.post('/api/journey/compare-taste')
def journey_compare_taste(body: TasteComparisonRequest, current=Depends(csrf)):
    """One taste edit only; compare the old combination under the same new taste."""
    try:
        with action_gate.attempt(), journey_gate.attempt():
            inputs=action_inputs(body,current)
            payload=body.request.model_dump()
            before=compute_journey(payload,current,inputs,validated_plan_id=body.planId)['plans'][0]
            updated=deepcopy(payload)
            updated['preferences'].setdefault('targets',{})[body.feature]={
                'value':body.value,'weight':0 if body.value is None else 3 if body.important else 1}
            validate_journey(updated,inputs[1],inputs[0]['creditLimit'])
            reevaluated=compute_journey(updated,current,inputs,validated_plan_id=body.planId)['plans'][0]
            answer=compute_journey(updated,current,inputs)
            return {'request':updated,'result':answer,'before':before,'beforeReevaluated':reevaluated,
                'feature':body.feature,'sameConditions':True,
                'notice':'과목·시간·잠금·학점은 유지했어요. 이전 조합도 변경 후 취향 기준으로 다시 평가합니다.'}
    except (AcademicBusy,RecommendationError,EmbeddingUnavailable) as error:
        raise action_error(error) from None


@app.post('/api/journey/undo-taste')
def journey_undo_taste(body: TasteUndoRequest,current=Depends(csrf)):
    try:
        with action_gate.attempt(),journey_gate.attempt():
            inputs=action_inputs(body,current)
            answer=compute_journey(body.request.model_dump(),current,inputs,validated_plan_id=body.planId)
            return {'plan':answer['plans'][0],'meta':answer['meta']}
    except (AcademicBusy,RecommendationError,EmbeddingUnavailable) as error:
        raise action_error(error) from None


@app.post('/api/journey/recovery')
def journey_recovery(body: JourneyActionRequest, current=Depends(csrf)):
    try:
        with action_gate.attempt(), journey_gate.attempt():
            inputs=action_inputs(body,current)
            payload=body.request.model_dump()
            baseline=calculate_journey(body.request,current,inputs=inputs)
            return suggest_recovery(payload,inputs[1],baseline,lambda value, seconds:compute_journey(
                value,current,inputs,max_seconds=seconds,max_nodes=4000))
    except (AcademicBusy,RecommendationError,EmbeddingUnavailable) as error:
        raise action_error(error) from None


@app.post('/api/journey/replace-elective')
def journey_replace_elective(body: ReplaceElectiveRequest, current=Depends(csrf)):
    try:
        with action_gate.attempt(), journey_gate.attempt():
            inputs=action_inputs(body,current)
            payload=body.request.model_dump()
            base=compute_journey(payload,current,inputs,validated_plan_id=body.planId)['plans'][0]
            return replace_elective(payload,inputs[1],base,body.courseId,
                lambda value,subset:compute_journey(value,current,(inputs[0],subset),max_seconds=2,max_nodes=15000),
                lambda value,plan_id:compute_journey(value,current,inputs,validated_plan_id=plan_id))
    except (AcademicBusy,RecommendationError,EmbeddingUnavailable) as error:
        raise action_error(error) from None

@app.post("/api/journey/recommend")
def journey_recommendation(body: JourneyRequest, current=Depends(user)):
    started=monotonic();timing={'requiredCount':len(body.courseIds),'status':'error','errorCode':None,'cacheHit':False}
    try:
        with journey_gate.attempt():
            answer=calculate_journey(body, current)
            timing.update(answer['meta']['performance'],status=answer['meta']['status'],plans=len(answer['plans']),
                engine=(answer['meta'].get('solver') or {}).get('engine','not-needed'),candidateCount=answer['meta'].get('candidateCount',0),nodes=answer['meta'].get('nodes',0))
            return answer
    except AcademicBusy:
        timing['errorCode']='rate_limit'
        raise HTTPException(status_code=429, detail={"code":"journey_busy", "message":"시간표를 계산 중이거나 요청이 많습니다. 잠시 후 다시 시도해 주세요."}, headers={"Retry-After":"60"}) from None
    except (RecommendationError, EmbeddingUnavailable) as error:
        timing['errorCode']=getattr(error,'code','model_unavailable')
        raise handle_error(error) from None
    finally:
        timing['responseMs']=round((monotonic()-started)*1000,2)
        try:Observatory(store()).timing(current,timing)
        except sqlite3.Error:pass  # Optional measurements must not replace a usable recommendation.

@app.get('/api/journey/preferences')
def journey_preferences(current=Depends(user)):
    return {'value':PreparedStore(store()).preferences(current['id'])}

@app.post('/api/journey/evidence')
def journey_evidence(body: JourneyEvidenceRequest, current=Depends(csrf)):
    """Explicit, authenticated excerpts. Never add raw reviews to plan/save APIs."""
    try:
        with evidence_gate.attempt():
            context,catalog = journey_inputs(body.request,current)
            meta = context['meta']
            if body.dataVersion != meta['dataVersion'] or body.policyVersion != meta.get('policyVersion'):
                raise problem('과목 또는 개인 조건이 바뀌었어요. 다시 추천한 뒤 근거를 확인해 주세요.', 'catalog_changed', 409)
            review_meta = meta.get('reviewAnalysis')
            analysis = None
            if current['mode'] == 'sample' and not meta.get('syntheticReviewDemo') and not meta.get('privateReviewPilot'):
                analysis = sample_analysis(body.request.analyzer, context['catalog'])
            version = review_version(review_meta)
            if body.reviewVersion != version:
                raise problem('강의평 분석 자료가 바뀌었어요. 다시 추천한 뒤 확인해 주세요.', 'analysis_changed', 409)
            course = next((c for c in catalog if any(s['id'] == body.sectionId for s in c['sections'])), None)
            if (not course or not course.get('eligible') or
                course['id'] not in body.request.courseIds and not (
                    body.request.general.autoAdd and course['category'] == '교양선택' and
                    body.sectionId in {s['id'] for s in automatic_elective_sections(course, body.request.general.model_dump())} and
                    course['id'] not in body.request.general.excludedCourseIds)):
                raise problem('현재 추천 후보에 없는 수업이에요.', 'section_not_available', 404)
            if not review_meta:
                return {'status': 'unavailable', 'groups': [], 'message': '이 수업에 연결된 강의평이 아직 없어요.'}
            if body.request.analyzer != review_meta['analyzer']:
                raise problem('연결된 분석 방식과 요청이 달라요.', 'analysis_changed', 409)
            section = next(s for s in course['sections'] if s['id'] == body.sectionId)
            profile = section.get('reviewProfile')
            if not profile or not profile.get('reviewCount'):
                return {'status': 'unavailable', 'groups': [], 'message': '이 수업에 연결된 강의평이 아직 없어요.'}
            if (body.evidenceSource == 'stored' or review_meta['analyzer'] != 'sbert-hybrid' or
                any(f.get('reviewStatus') == 'manual' for f in profile['featureProfiles'].values())):
                kind='prepared' if review_meta.get('analysisId') else 'batch'
                identifier=review_meta.get('analysisId') or review_meta['batchId']
                rows=ReviewVectorStore(store()).source_rows(kind,identifier,current)
                return reviewed_evidence(review_meta,section,body.request.preferences.get('targets',{}),rows)
            if not any(t.get('value') is not None and t.get('weight', 1) > 0
                       for t in body.request.preferences.get('targets', {}).values()):
                return {'status': 'empty', 'groups': [], 'message': '선택한 수업 취향이 없어 강의평 검색을 하지 않았어요.'}
            if analysis is None:
                if review_meta.get('batchId') and not review_meta.get('analysisId'):
                    analysis = store().batch(review_meta['batchId'],current['id'])
                    if not analysis: raise ValueError('private review batch not owned')
                    if review_meta.get('privateLocalReviews'):
                        analysis['meta']['referenceTerm']=review_meta.get('referenceTerm')
                else:
                    analysis = PreparedStore(store()).analysis(review_meta['analysisId'], review_meta['catalogFingerprint'])
            kind = 'prepared' if review_meta.get('analysisId') else 'batch'
            identifier = review_meta.get('analysisId') or review_meta['batchId']
            return ReviewVectorStore(store()).evidence(kind, identifier, current, analysis, section,
                body.request.preferences.get('targets', {}), get_embedder())
    except AcademicBusy:
        raise HTTPException(status_code=429, detail={'code': 'evidence_busy',
            'message': '강의평 근거를 조회 중이거나 요청이 많아요. 잠시 후 다시 시도해 주세요.'},
            headers={'Retry-After': '10'}) from None
    except VectorSearchUnavailable as error:
        raise problem(str(error), 'vector_search_unavailable', 503) from None
    except (RecommendationError, EmbeddingUnavailable) as error:
        raise handle_error(error) from None
    except ValueError:
        raise problem('연결된 강의평 자료를 확인하지 못했어요. 자료 연결과 버전을 다시 확인해 주세요.',
                      'review_evidence_unavailable', 409) from None

@app.put('/api/journey/preferences')
def save_journey_preferences(body: JourneyPreferencesRequest, current=Depends(csrf)):
    context = journey_context(current)
    if body.dataVersion != context['meta']['dataVersion']:
        raise problem('과목 목록 버전이 바뀌었습니다. 과목을 다시 확인해 주세요.', 'catalog_changed',409)
    try:
        payload = body.request.model_dump()
        validate_journey(payload, context['catalog'], context['creditLimit'])
        if current['mode'] != 'sample' and body.request.analyzer != context['analyzer']:
            raise RecommendationError('현재 연결된 분석 방식과 조건이 다릅니다.')
        PreparedStore(store()).save_preferences(current['id'], body.model_dump())
        return {'ok':True,'value':body.model_dump()}
    except RecommendationError as error:
        raise handle_error(error) from None

@app.get('/api/journey/plans')
def journey_plans(current=Depends(user)):
    return {'items':[p for p in store().plans(current['id']) if p.get('meta',{}).get('flow') == 'desktop-v1']}

@app.post('/api/journey/plans')
def save_journey_plan(body: SaveJourneyRequest, current=Depends(csrf)):
    try:
        digest = save_hash(body.model_dump(exclude={'requestId'}))
        replay = store().replay_save('plan',current['id'],body.requestId,digest)
        if replay is not None: return replay
        with journey_gate.attempt():
            answer = calculate_journey(body.request,current,validated_plan_id=body.planId)
        for key in ('dataVersion','analysisId','policyVersion'):
            if getattr(body,key) != answer['meta'].get(key):
                raise problem('자료 또는 개인 조건이 바뀌었습니다. 추천을 다시 확인한 뒤 저장해 주세요.','catalog_changed',409)
        review=answer['meta'].get('reviewAnalysis') or {}
        if (body.reviewVersion is not None or review.get('reviewAudit')) and body.reviewVersion!=review_version(review):
            raise problem('강의평 검수값이 바뀌었어요. 다시 추천한 뒤 저장해 주세요.','analysis_changed',409)
        plan = next((p for p in answer['plans'] if p['id']==body.planId),None)
        if not plan: raise problem('같은 조건의 추천 결과를 확인한 뒤 저장해 주세요.','plan_changed',409)
        answer['meta']['flow'] = 'desktop-v1'
        return store().save_plan(current['id'],body.name.strip() or plan['title'],plan,answer['meta'],
            body.request.model_dump(),request_id=body.requestId,request_hash=digest)
    except AcademicBusy:
        raise HTTPException(status_code=429,detail={'code':'journey_busy','message':'계산 중이거나 요청이 많습니다. 잠시 후 다시 시도해 주세요.'},headers={'Retry-After':'60'}) from None
    except (RecommendationError,EmbeddingUnavailable,ValueError) as error:
        if isinstance(error, RecommendationError) and error.code == 'plan_changed':
            raise problem(str(error),'plan_changed',409) from None
        raise handle_error(error) from None

@app.post("/api/reviews/analyze")
def review_analysis(body: ReviewRequest, request: Request):
    try:
        _, analysis = dataset(body, store().session(request.cookies.get(session_cookie())))
        if analysis is None:
            raise RecommendationError("분석실에서는 강의평 모드를 선택해 주세요.")
        return analysis
    except (RecommendationError, EmbeddingUnavailable) as error:
        raise handle_error(error) from error

@app.get("/api/review-batches")
def batches(current=Depends(user)):
    return {"items": store().list_batches(current["id"])}

@app.post("/api/review-batches")
def save_batch(body: SaveBatchRequest, current=Depends(csrf)):
    if body.dataSource != "provided-reviews" or not body.storageConsent:
        raise problem("직접 제공한 글에 대한 원문·분석 결과·벡터 저장 동의가 필요합니다.", "storage_consent_required")
    try:
        digest = save_hash(body.model_dump(exclude={"requestId"})) if body.requestId else None
        replay = store().replay_save("batch", current["id"], body.requestId, digest)
        if replay is not None:
            return replay
        catalog, analysis = dataset(body, current)
        reviews, _ = validate_reviews([r.model_dump() for r in body.reviews], catalog)
        embedder = get_embedder() if body.analyzer == "sbert-hybrid" else None
        vectors = embedder.encode([r["text"] for r in reviews]) if embedder else []
        analysis["meta"].update({"vectorCount": len(vectors), "vectorDimension": len(vectors[0]) if vectors else None})
        return store().save_batch(reviews, analysis, current["id"], vectors, getattr(embedder, "model_revision", "none"), request_id=body.requestId, request_hash=digest)
    except (RecommendationError, EmbeddingUnavailable, ValueError) as error:
        raise handle_error(error) from error

@app.delete("/api/review-batches/{identifier}")
def remove_batch(identifier: str, current=Depends(csrf)):
    if not store().delete_batch(identifier, current["id"]):
        raise problem("저장 분석을 찾을 수 없어요.", "batch_not_found", 404)
    clear_vector_cache()
    clear_reranker_cache()
    return {"ok": True}

@app.post("/api/recommend")
def recommendation(body: RecommendationRequest, request: Request):
    try:
        return calculate(body, store().session(request.cookies.get(session_cookie())))
    except (RecommendationError, EmbeddingUnavailable) as error:
        raise handle_error(error) from error

@app.get("/api/preferences")
def preferences(current=Depends(user)):
    return {"value": store().preferences(current["id"])}

@app.put("/api/preferences")
def preferences_save(body: RecommendationRequest, current=Depends(csrf)):
    try:
        validate(body.model_dump(), store().catalog(), SNAPSHOT["maxCredits"])
    except RecommendationError as error:
        raise handle_error(error) from error
    safe = body.model_dump()
    safe.pop("reviews", None)
    safe["rightsConfirmed"] = False
    store().save_preferences(current["id"], safe)
    return {"ok": True}

@app.get("/api/plans")
def plans(current=Depends(user)):
    return {"items": store().plans(current["id"])}

@app.post("/api/plans")
def plan_save(body: SavePlanRequest, current=Depends(csrf)):
    try:
        digest = save_hash(body.model_dump(exclude={"requestId"})) if body.requestId else None
        replay = store().replay_save("plan", current["id"], body.requestId, digest)
        if replay is not None:
            return replay
        result = calculate(body.request, current)
        plan = next((p for p in result["plans"] if p["id"] == body.planId), None)
        if not plan:
            raise problem("같은 조건으로 추천을 다시 실행한 뒤 저장해 주세요.", "plan_changed", 409)
        return store().save_plan(current["id"], body.name.strip() or plan["title"], plan, result["meta"], body.request.model_dump(), request_id=body.requestId, request_hash=digest)
    except (RecommendationError, EmbeddingUnavailable, ValueError) as error:
        raise handle_error(error) from error

@app.patch("/api/plans/{identifier}")
def plan_rename(identifier: str, body: NameRequest, current=Depends(csrf)):
    if not body.name.strip():
        raise problem("이름을 입력해 주세요.")
    if not store().rename_plan(identifier, current["id"], body.name.strip()):
        raise problem("시간표를 찾을 수 없어요.", "plan_not_found", 404)
    return {"ok": True}

@app.delete("/api/plans/{identifier}")
def plan_delete(identifier: str, current=Depends(csrf)):
    if not store().delete_plan(identifier, current["id"]):
        raise problem("시간표를 찾을 수 없어요.", "plan_not_found", 404)
    return {"ok": True}

frontend_root = Path(__file__).resolve().parents[2] / "frontend" / "journey"
# Team checkout serves only the current user flow. Historical dashboards are not bundled.
app.mount("/", StaticFiles(directory=frontend_root, html=True), name="web")
