"""خدمة جدولة الامتحانات القابلة للملاحظة."""
import os
import time
from datetime import date
from urllib.parse import quote

import httpx
from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, Field, field_validator

from observability import request_id, setup

ROOM_SERVICE_URL = os.getenv("ROOM_SERVICE_URL", "http://127.0.0.1:8001").rstrip("/")
ROOM_SERVICE_TIMEOUT = float(os.getenv("ROOM_SERVICE_TIMEOUT", "2.0"))
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "3"))
BACKOFF_START_SECONDS = 0.5

app = FastAPI(title="Exam Scheduler Service")
log = setup(app, "exam-scheduler")


class ExamRequest(BaseModel):
    exam_id: str = Field(pattern=r"^EX-\d{3,}$", examples=["EX-101"])
    course_code: str = Field(pattern=r"^[A-Z]{4}\d{4}$", examples=["BSWE4123"])
    day: date
    start_hour: int = Field(ge=8, le=20)
    end_hour: int = Field(ge=8, le=20)
    students: int = Field(ge=1, le=500)

    @field_validator("day")
    @classmethod
    def day_not_in_past(cls, value):
        if value < date.today():
            raise ValueError("day must not be in the past")
        return value

    @field_validator("end_hour")
    @classmethod
    def end_after_start(cls, value, info):
        if "start_hour" in info.data and value <= info.data["start_hour"]:
            raise ValueError("end_hour must be later than start_hour")
        return value


class RoomServiceProblem(Exception):
    def __init__(self, status: int, reason: str):
        self.status = status
        self.reason = reason
        super().__init__(reason)


def call_room_service(method: str, path: str, body: dict | None = None) -> httpx.Response:
    """Call the room service; retry temporary failures with the same request id."""
    url = f"{ROOM_SERVICE_URL}{path}"
    rid = request_id()
    last_reason = "unknown error"
    last_kind = "error"

    for attempt in range(1, MAX_RETRIES + 2):
        try:
            with httpx.Client(timeout=ROOM_SERVICE_TIMEOUT) as client:
                reply = client.request(method, url, json=body, headers={"X-Request-ID": rid})
        except httpx.TimeoutException:
            last_reason, last_kind = f"timeout after {ROOM_SERVICE_TIMEOUT}s", "timeout"
        except httpx.ConnectError:
            last_reason, last_kind = "connection failed", "unreachable"
        except httpx.RequestError as error:
            last_reason, last_kind = type(error).__name__, "unreachable"
        else:
            if reply.status_code < 500:
                if attempt > 1:
                    log.info("room service answered", extra={"fields": {"method": method, "path": path, "attempt": attempt, "status": reply.status_code}})
                return reply
            last_reason, last_kind = f"HTTP {reply.status_code}", "bad_gateway"

        if attempt > MAX_RETRIES:
            status = 504 if last_kind == "timeout" else 503 if last_kind == "unreachable" else 502
            log.error("room service failed after retries", extra={"fields": {"method": method, "path": path, "attempt": attempt, "reason": last_reason, "status": status}})
            raise RoomServiceProblem(status, last_reason)

        wait_seconds = BACKOFF_START_SECONDS * (2 ** (attempt - 1))
        log.warning("retrying room service", extra={"fields": {"method": method, "path": path, "attempt": attempt, "next_attempt": attempt + 1, "reason": last_reason, "wait_seconds": wait_seconds}})
        time.sleep(wait_seconds)

    raise RoomServiceProblem(503, "Room Booking Service is unavailable")


def safe_call(method: str, path: str, body: dict | None = None) -> httpx.Response:
    try:
        return call_room_service(method, path, body)
    except RoomServiceProblem as problem:
        messages = {502: "Room Booking Service returned an error", 503: "Room Booking Service is unavailable", 504: "Room Booking Service did not answer in time"}
        raise HTTPException(problem.status, messages[problem.status])


def read_list(path: str) -> list[dict]:
    reply = safe_call("GET", path)
    if reply.status_code != 200:
        raise HTTPException(502, f"Room Booking Service returned {reply.status_code}")
    return reply.json()


def exam_result(exam: ExamRequest, booking: dict, room: dict) -> dict:
    return {"exam_id": exam.exam_id, "course_code": exam.course_code, "day": exam.day.isoformat(),
            "start_hour": exam.start_hour, "end_hour": exam.end_hour, "students": exam.students,
            "booking_id": booking["id"], "room": {"id": room["id"], "building": room["building"], "capacity": room["capacity"]}}


def make_booking_data(exam: ExamRequest, room_id: str) -> dict:
    return {"room_id": room_id, "booking_date": exam.day.isoformat(), "start_hour": exam.start_hour,
            "end_hour": exam.end_hour, "purpose": f"Exam {exam.exam_id}: {exam.course_code}; {exam.students} students"}


def booking_matches_exam(booking: dict, exam: ExamRequest) -> bool:
    return (booking.get("booking_date") == exam.day.isoformat() and booking.get("start_hour") == exam.start_hour
            and booking.get("end_hour") == exam.end_hour
            and booking.get("purpose") == f"Exam {exam.exam_id}: {exam.course_code}; {exam.students} students")


def is_busy(room_id: str, exam: ExamRequest, bookings: list[dict]) -> bool:
    for booking in bookings:
        if booking.get("room_id") == room_id and booking.get("booking_date") == exam.day.isoformat():
            if exam.start_hour < booking.get("end_hour", 0) and booking.get("start_hour", 0) < exam.end_hour:
                return True
    return False


@app.get("/config")
def config():
    return {"room_service_url": ROOM_SERVICE_URL, "timeout_seconds": ROOM_SERVICE_TIMEOUT,
            "max_retries": MAX_RETRIES, "first_backoff_seconds": BACKOFF_START_SECONDS}


@app.post("/exams", status_code=201)
def schedule_exam(exam: ExamRequest, response: Response):
    booking_id = f"EXAM-{exam.exam_id}"
    encoded_id = quote(booking_id, safe="")

    old_reply = safe_call("GET", f"/bookings/{encoded_id}")
    if old_reply.status_code == 200:
        old_booking = old_reply.json()
        if not booking_matches_exam(old_booking, exam):
            raise HTTPException(409, "This exam id was already used with different details")
        room_reply = safe_call("GET", f"/rooms/{quote(old_booking['room_id'], safe='')}")
        if room_reply.status_code != 200:
            raise HTTPException(502, "The booked room is unavailable")
        response.status_code = 200
        return exam_result(exam, old_booking, room_reply.json())
    if old_reply.status_code != 404:
        raise HTTPException(502, f"Room Booking Service returned {old_reply.status_code}")

    rooms = read_list("/rooms")
    bookings = read_list("/bookings")
    available = [room for room in rooms if room["capacity"] >= exam.students and not is_busy(room["id"], exam, bookings)]
    available.sort(key=lambda room: (room["capacity"], room["id"]))
    if not available:
        raise HTTPException(409, "There is no free room large enough for this exam")

    chosen = available[0]
    booking_reply = safe_call("PUT", f"/bookings/{encoded_id}", make_booking_data(exam, chosen["id"]))
    if booking_reply.status_code == 409:
        raise HTTPException(409, "The room became unavailable while scheduling the exam")
    if booking_reply.status_code == 404:
        raise HTTPException(409, "The selected room no longer exists")
    if booking_reply.status_code not in (200, 201):
        raise HTTPException(502, f"Room Booking Service returned {booking_reply.status_code}")
    return exam_result(exam, booking_reply.json(), chosen)
