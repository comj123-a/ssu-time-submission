"""Explicit local Python rusaint provider, with an optional legacy loopback bridge."""
import os
from collections import deque
from contextlib import contextmanager
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, ValidationError
from typing import Annotated, Literal
from .usaint_python import python_status, fetch_snapshot, UsaintPythonUnavailable

ShortText = Annotated[StrictStr, Field(max_length=200)]
Points = Annotated[float, Field(ge=0, le=5000, allow_inf_nan=False)]


class SafeModel(BaseModel):
    # Adapter errors or echoed secrets are never persisted as arbitrary dictionaries.
    model_config = ConfigDict(extra="ignore", strict=True)


class CompletedCourse(SafeModel):
    code: ShortText
    name: ShortText
    credits: Points | None = None
    category: ShortText | None = None
    status: ShortText | None = None


class Graduation(SafeModel):
    completed: Points | None = None
    required: Points | None = None


class Requirement(SafeModel):
    name: ShortText
    category: ShortText | None = None
    required: Points | None = None
    completed: Points | None = None
    remaining: Points | None = None
    satisfied: StrictBool | None = None
    unit: Literal["credits", "count", "unknown"] = "unknown"


class SourceStatus(SafeModel):
    profile: Literal["fresh", "unknown"] = "unknown"
    grades: Literal["fresh", "unknown"] = "unknown"
    graduation: Literal["fresh", "unknown"] = "unknown"


class CreditTerm(SafeModel):
    year: Annotated[StrictInt, Field(ge=2000, le=2100)]
    semester: Literal['1', '2']


class CreditSemester(CreditTerm):
    gpa: Annotated[float, Field(ge=0, le=4.5, allow_inf_nan=False)]
    registeredCredits: Annotated[float, Field(ge=0, le=40, allow_inf_nan=False)]
    excludedCredits: Annotated[float, Field(ge=0, le=20, allow_inf_nan=False)]
    academicProbation: StrictBool
    flunked: StrictBool


class CreditHistory(SafeModel):
    status: Literal['fresh', 'unknown'] = 'unknown'
    targetTerm: CreditTerm | None = None
    capturedAt: Annotated[StrictStr, Field(max_length=50)] | None = None
    isTransferStudent: StrictBool | None = None
    semesters: Annotated[list[CreditSemester], Field(max_length=2)] = Field(default_factory=list)


class AcademicProfile(SafeModel):
    name: Annotated[StrictStr, Field(min_length=1,max_length=100)]
    department: ShortText | None = None
    college: ShortText | None = None
    major: ShortText | None = None
    admissionYear: Annotated[StrictInt,Field(ge=2000,le=2100)] | None = None
    grade: ShortText | StrictInt | None = None
    term: ShortText | StrictInt | None = None
    completedCourses: Annotated[list[CompletedCourse],Field(max_length=500)] = Field(default_factory=list)
    graduation: Graduation = Field(default_factory=Graduation)
    # Only allowed audit-row fields are accepted. Overlapping rows are not summed.
    requirements: Annotated[list[Requirement],Field(max_length=100)] = Field(default_factory=list)
    maxCredits: Annotated[StrictInt,Field(ge=1,le=40)] | None = None
    creditLimitSource: ShortText | None = None
    sourceStatus: SourceStatus = Field(default_factory=SourceStatus)
    creditHistory: CreditHistory = Field(default_factory=CreditHistory)


class AcademicUnavailable(RuntimeError):
    pass


class AcademicBusy(AcademicUnavailable):
    pass


class LoginGate:
    """Process-local protection for a single loopback demo, not a public rate limiter."""
    def __init__(self, limit=5, window=300, clock=monotonic):
        self.limit, self.window, self.clock = limit, window, clock
        self.attempts, self.lock, self.active = deque(), Lock(), False

    @contextmanager
    def attempt(self):
        with self.lock:
            now = self.clock()
            while self.attempts and self.attempts[0] <= now-self.window:
                self.attempts.popleft()
            if self.active:
                raise AcademicBusy("학교 정보를 조회 중입니다. 현재 요청이 끝난 뒤 다시 시도해 주세요.")
            if len(self.attempts) >= self.limit:
                raise AcademicBusy("학교 인증 시도 횟수가 많습니다. 5분 뒤 다시 시도해 주세요.")
            self.active = True
            self.attempts.append(now)
        try:
            yield
        finally:
            with self.lock:
                self.active = False


login_gate = LoginGate()


def internal_address():
    address = os.environ.get("SSU_USAINT_ADAPTER_URL", "")
    try:
        parsed = urlsplit(address)
        valid = (parsed.scheme == "http" and parsed.hostname in ("127.0.0.1","localhost","::1")
                 and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment
                 and parsed.path in ("", "/") and parsed.port is not None)
    except ValueError:
        valid = False
    return address.rstrip("/") if valid else None


def academic_status():
    provider = os.environ.get("SSU_USAINT_PROVIDER", "python")
    if provider == "python":
        setup = python_status()
        return {"configured": setup["available"], "enabled": os.environ.get("SSU_ENABLE_USAINT") == "1" and setup["available"],
                "provider": "python-rusaint", "packageVersion": setup["version"], "verifiedWithRealAccount": False,
                "message": "Python 연동 준비됨 · 실제 계정 검증 전" if setup["available"] else "rusaint==0.16.3 설치·DLL 로딩을 확인해 주세요."}
    if provider != "bridge":
        return {"configured": False, "enabled": False, "provider": "unsupported", "verifiedWithRealAccount": False,
                "message": "지원하지 않는 학교 연동 설정입니다."}
    configured = bool(os.environ.get("SSU_USAINT_ADAPTER_URL"))
    key_ready = len(os.environ.get("SSU_USAINT_ADAPTER_KEY", "")) >= 32
    enabled = os.environ.get("SSU_ENABLE_USAINT") == "1" and bool(internal_address()) and key_ready
    return {"configured": configured, "enabled": enabled, "provider": "rust-bridge", "verifiedWithRealAccount": False,
            "message": "실제 계정 검증 전입니다. 예제 체험은 학교 로그인 없이 가능합니다."}


def fetch_academic(student_id, password):
    if not academic_status()["enabled"]:
        raise AcademicUnavailable("실제 유세인트 연동은 준비·검증 중입니다. 예제 체험을 사용해 주세요. 학교 인증을 수행하지 않았습니다.")
    if os.environ.get("SSU_USAINT_PROVIDER", "python") == "python":
        try:
            profile = fetch_snapshot(student_id, password)
        except UsaintPythonUnavailable:
            raise AcademicUnavailable("학교 인증 또는 학사정보 조회를 완료하지 못했습니다. 입력 정보와 학교 접속 상태를 확인해 주세요.") from None
        return normalize_snapshot({"source": "usaint", "profile": profile})
    return fetch_bridge(student_id, password)


def fetch_bridge(student_id, password):
    address = internal_address()
    try:
        with httpx.Client(timeout=90, trust_env=False, follow_redirects=False) as client:
            response = client.post(address.rstrip("/") + "/snapshot", json={"studentId": student_id, "password": password},
                                   headers={"Authorization": "Bearer " + os.environ["SSU_USAINT_ADAPTER_KEY"]})
            if response.status_code == 401:
                raise AcademicUnavailable("학교 인증에 실패했습니다. 입력 정보를 확인해 주세요.")
            if response.status_code != 200:
                raise AcademicUnavailable("학교 정보 조회를 완료하지 못했습니다. 잠시 후 다시 시도해 주세요.")
            if len(response.content) > 512_000:
                raise AcademicUnavailable("학교 연동 응답 크기가 허용 범위를 넘었습니다.")
            data = response.json()
    except (httpx.HTTPError, ValueError) as error:
        raise AcademicUnavailable("학교 연동 모듈과 통신하지 못했습니다.") from error
    return normalize_snapshot(data)


def normalize_snapshot(data):
    # Never accept an echoed credential or an arbitrary whole upstream response.
    if not isinstance(data, dict) or data.get("source") != "usaint" or not isinstance(data.get("profile"), dict):
        raise AcademicUnavailable("학교 연동 응답 형식이 올바르지 않습니다.")
    try:
        snapshot = AcademicProfile.model_validate(data["profile"]).model_dump()
    except ValidationError as error:
        raise AcademicUnavailable("학교 프로필 확인에 실패했습니다.") from error
    snapshot["remaining"] = {}  # Individual audit rows are the source, not invented totals.
    snapshot.update({"mode": "usaint", "academicConnected": True, "embeddingsConnected": False,
                     "catalogConnected": False, "warning": "학교 정보와 가상 강의 목록을 혼합해 추천하지 않습니다. 실제 개설 강의 연결이 필요합니다."})
    return snapshot
