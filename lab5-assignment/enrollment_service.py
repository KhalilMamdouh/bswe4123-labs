"""خدمة التسجيل مع مفاتيح idempotency ومحاكاة ضياع الرد."""
import asyncio
import hashlib
import os
import threading
import time
from datetime import datetime, timezone

import httpx
from fastapi import FastAPI, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

from observability import request_id, setup

COURSES_URL = os.getenv("COURSES_URL", "http://127.0.0.1:8001").rstrip("/")
TIMEOUT = float(os.getenv("COURSES_TIMEOUT", "2.0"))
LOSE_FIRST_REPLY = os.getenv("LOSE_FIRST_REPLY") == "1"
IDEMPOTENCY_TTL = float(os.getenv("IDEMPOTENCY_TTL", str(24 * 60 * 60)))

app = FastAPI(title="Enrollment Service")
seen_request_ids: set[str] = set()


@app.middleware("http")
async def lose_first_reply(request: Request, call_next):
    """نفّذ العمل ثم أخّر أول رد 3 ثوانٍ لمحاكاة ضياع الرد فقط."""
    response = await call_next(request)
    rid = request.headers.get("X-Request-ID")
    if LOSE_FIRST_REPLY and request.method == "POST" and rid and rid not in seen_request_ids:
        seen_request_ids.add(rid)
        await asyncio.sleep(3)
    return response


log = setup(app, "enrollment")
courses_api = httpx.Client(base_url=COURSES_URL, timeout=TIMEOUT)


class EnrollmentRequest(BaseModel):
    student_id: str = Field(pattern=r"^\d{9}$", examples=["120201234"])
    course_code: str = Field(pattern=r"^[A-Z]{4}\d{4}$", examples=["BSWE4321"])


enrollments: dict[str, set[str]] = {}
saved_replies: dict[str, dict] = {}
idempotency_lock = threading.Lock()


def now_seconds() -> float:
    return time.time()


def fingerprint(request: EnrollmentRequest) -> str:
    return hashlib.sha256(request.model_dump_json().encode()).hexdigest()


def fetch_course(code: str) -> dict:
    started = time.perf_counter()
    try:
        reply = courses_api.get(f"/courses/{code}", headers={"X-Request-ID": request_id()})
    except httpx.TimeoutException:
        log.warning("courses service timed out", extra={"fields": {"code": code, "timeout_s": TIMEOUT}})
        raise HTTPException(504, "The Courses Service did not answer in time")
    except httpx.ConnectError:
        log.error("courses service unreachable", extra={"fields": {"code": code, "url": COURSES_URL}})
        raise HTTPException(503, "The Courses Service is unavailable")
    except httpx.RequestError as error:
        log.error("courses service request failed", extra={"fields": {"code": code, "error": type(error).__name__}})
        raise HTTPException(503, "The Courses Service is unavailable")

    log.info("called courses service", extra={"fields": {
        "code": code, "status": reply.status_code,
        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
    }})
    if reply.status_code == 404:
        raise HTTPException(404, f"Course {code} not found")
    if reply.status_code >= 500:
        log.error("courses service failed", extra={"fields": {"code": code, "status": reply.status_code}})
        raise HTTPException(502, "The Courses Service failed to answer correctly")
    return reply.json()


@app.get("/config")
def config():
    return {"courses_url": COURSES_URL, "timeout_seconds": TIMEOUT,
            "lose_first_reply": LOSE_FIRST_REPLY, "idempotency_ttl_seconds": IDEMPOTENCY_TTL}


@app.post("/enrollments", status_code=201)
def enroll(
    request: EnrollmentRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, min_length=8, max_length=64),
):
    key_fingerprint = fingerprint(request)
    reserved = False

    if idempotency_key:
        with idempotency_lock:
            saved = saved_replies.get(idempotency_key)
            if saved and saved["state"] == "completed":
                if now_seconds() - saved["saved_at"] > IDEMPOTENCY_TTL:
                    del saved_replies[idempotency_key]
                    saved = None
                elif saved["fingerprint"] != key_fingerprint:
                    raise HTTPException(422, "This Idempotency-Key was already used for a different request")
                else:
                    log.info("idempotent replay", extra={"fields": {"key": idempotency_key}})
                    response.status_code = 200
                    response.headers["Idempotent-Replayed"] = "true"
                    return saved["body"]
            if saved and saved["state"] == "in_progress":
                if saved["fingerprint"] != key_fingerprint:
                    raise HTTPException(422, "This Idempotency-Key was already used for a different request")
                raise HTTPException(409, "A request with this Idempotency-Key is still in progress")
            saved_replies[idempotency_key] = {
                "state": "in_progress", "fingerprint": key_fingerprint, "started_at": now_seconds()
            }
            reserved = True

    try:
        course = fetch_course(request.course_code)
        taken = sum(request.course_code in codes for codes in enrollments.values())
        if taken >= course["capacity"]:
            raise HTTPException(409, "The course is full")
        codes = enrollments.setdefault(request.student_id, set())
        if request.course_code in codes:
            raise HTTPException(409, "The student is already enrolled")
        codes.add(request.course_code)
        body = {"student_id": request.student_id, "course": course}

        if idempotency_key:
            with idempotency_lock:
                saved_replies[idempotency_key] = {
                    "state": "completed", "fingerprint": key_fingerprint,
                    "body": body, "saved_at": now_seconds(),
                }
        log.info("student enrolled", extra={"fields": {
            "student_id": request.student_id, "code": request.course_code, "key": idempotency_key
        }})
        return body
    except Exception:
        if idempotency_key and reserved:
            with idempotency_lock:
                current = saved_replies.get(idempotency_key)
                if current and current["state"] == "in_progress":
                    del saved_replies[idempotency_key]
        raise


@app.get("/students/{student_id}/schedule")
def schedule(student_id: str):
    codes = sorted(enrollments.get(student_id, set()))
    return {"student_id": student_id, "courses": [fetch_course(code) for code in codes]}
