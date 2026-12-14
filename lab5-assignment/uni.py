"""عميل سطر أوامر للخدمات الجامعية في الواجب الخامس."""
import argparse
import hashlib
import json
import os
import sys
import time
import uuid
from datetime import datetime

import httpx

COURSES_URL = os.getenv("UNI_COURSES_URL", "http://127.0.0.1:8001").rstrip("/")
ENROLL_URL = os.getenv("UNI_ENROLL_URL", "http://127.0.0.1:8002").rstrip("/")
TIMEOUT = float(os.getenv("UNI_TIMEOUT", "2.0"))
RETRIES = int(os.getenv("UNI_RETRIES", "3"))
LOG_FILE = os.getenv("UNI_LOG_FILE", "client.log")


def log(level: str, message: str, rid: str, **fields):
    entry = {"time": datetime.now().isoformat(timespec="milliseconds"), "level": level,
             "service": "client", "request_id": rid, "message": message, **fields}
    with open(LOG_FILE, "a", encoding="utf-8") as file:
        file.write(json.dumps(entry, ensure_ascii=False) + "\n")


def call(method: str, url: str, body: dict | None = None,
         key: str | None = None, force_retry: bool = False):
    """أرسل عملية، ولا تعيد المحاولة إلا إذا كانت آمنة أو لها مفتاح idempotency."""
    rid = uuid.uuid4().hex[:12]
    headers = {"X-Request-ID": rid}
    if key:
        headers["Idempotency-Key"] = key
    safe = method in ("GET", "PUT", "DELETE") or key is not None or force_retry
    attempts_allowed = RETRIES if safe else 1
    path = "/" + url.split("//", 1)[1].split("/", 1)[1]
    started = time.perf_counter()

    for attempt in range(1, attempts_allowed + 1):
        try:
            reply = httpx.request(method, url, json=body, headers=headers, timeout=TIMEOUT)
            if reply.status_code < 500:
                log("INFO", "request", rid, method=method, path=path, status=reply.status_code,
                    attempts=attempt, replayed=reply.headers.get("Idempotent-Replayed") == "true",
                    duration_ms=round((time.perf_counter() - started) * 1000, 1))
                return reply, rid
            reason = f"status {reply.status_code}"
        except httpx.TimeoutException:
            reason = "timeout"
        except httpx.ConnectError:
            reason = "cannot connect"
        except httpx.RequestError as error:
            reason = type(error).__name__
        log("WARNING", "attempt failed", rid, attempt=attempt, reason=reason)
        if attempt < attempts_allowed:
            time.sleep(0.5 * (2 ** (attempt - 1)))

    log("ERROR", "operation failed", rid, method=method, path=path,
        attempts=attempts_allowed, duration_ms=round((time.perf_counter() - started) * 1000, 1))
    return None, rid


def show(reply, rid: str, ok_text: str) -> bool:
    if reply is None:
        print(f"? لا يوجد رد: النتيجة UNKNOWN، تحقق قبل إعادة المحاولة. [request {rid}]")
        return False
    if reply.status_code < 300:
        replayed = " (تمت إعادة نفس الإجابة)" if reply.headers.get("Idempotent-Replayed") else ""
        print(f"OK {reply.status_code} {ok_text}{replayed} [request {rid}]")
        return True
    try:
        error = reply.json().get("error", {})
    except ValueError:
        error = {}
    print(f"X {reply.status_code} {error.get('message', reply.text)} [request {rid}]")
    for detail in error.get("details", []):
        print(f"    {detail.get('field')}: {detail.get('problem')}")
    return False


def cmd_courses(args):
    reply, rid = call("GET", f"{COURSES_URL}/courses")
    if show(reply, rid, "courses:"):
        for course in reply.json():
            print(f"    {course['code']} {course['title']:<40} credits {course['credits']} capacity {course['capacity']}")


def cmd_add_course(args):
    body = {"code": args.code, "title": args.title, "credits": args.credits, "capacity": args.capacity}
    reply, rid = call("PUT", f"{COURSES_URL}/courses/{args.code}", body)
    return show(reply, rid, f"course {args.code} saved")


def cmd_enroll(args):
    key = None if args.no_key else (args.key or uuid.uuid4().hex)
    body = {"student_id": args.student, "course_code": args.code}
    reply, rid = call("POST", f"{ENROLL_URL}/enrollments", body, key=key, force_retry=args.force_retry)
    return show(reply, rid, f"{args.student} enrolled in {args.code}")


def cmd_schedule(args):
    reply, rid = call("GET", f"{ENROLL_URL}/students/{args.student}/schedule")
    if show(reply, rid, f"schedule of {args.student}:"):
        for course in reply.json()["courses"]:
            print(f"    {course['code']} {course['title']}")


def cmd_enroll_batch(args):
    with open(args.file, encoding="utf-8") as file:
        lines = [line.strip() for line in file if line.strip() and not line.startswith("#")]
    results = {"ok": 0, "replayed": 0, "rejected": 0, "unknown": 0}
    started = time.perf_counter()
    stable_file = os.path.abspath(args.file)
    for number, line in enumerate(lines, 1):
        try:
            student, code = [part.strip() for part in line.split(",", 1)]
        except ValueError:
            print(f"[{number:>3}/{len(lines)}] invalid line: {line}")
            results["rejected"] += 1
            continue
        key = None if args.no_key else hashlib.sha256(f"{stable_file}:{line}".encode()).hexdigest()[:32]
        reply, rid = call("POST", f"{ENROLL_URL}/enrollments",
                          {"student_id": student, "course_code": code}, key=key)
        if reply is None:
            results["unknown"] += 1
        elif reply.headers.get("Idempotent-Replayed"):
            results["replayed"] += 1
        elif reply.status_code < 300:
            results["ok"] += 1
        else:
            results["rejected"] += 1
        status = reply.status_code if reply is not None else "???"
        print(f"[{number:>3}/{len(lines)}] {student} {code} -> {status}", flush=True)
    print(f"\n{results} in {time.perf_counter() - started:.1f} s")
    return results["unknown"] == 0


parser = argparse.ArgumentParser(prog="uni", description="عميل الخدمات الجامعية")
sub = parser.add_subparsers(required=True)
p = sub.add_parser("courses", help="list all courses")
p.set_defaults(func=cmd_courses)
p = sub.add_parser("add-course", help="create or replace a course")
p.add_argument("code"); p.add_argument("title"); p.add_argument("credits", type=int); p.add_argument("capacity", type=int)
p.set_defaults(func=cmd_add_course)
p = sub.add_parser("enroll", help="enroll a student in a course")
p.add_argument("student"); p.add_argument("code"); p.add_argument("--no-key", action="store_true")
p.add_argument("--key"); p.add_argument("--force-retry", action="store_true")
p.set_defaults(func=cmd_enroll)
p = sub.add_parser("schedule", help="show a student's schedule")
p.add_argument("student"); p.set_defaults(func=cmd_schedule)
p = sub.add_parser("enroll-batch", help="enroll every student,course line")
p.add_argument("file"); p.add_argument("--no-key", action="store_true")
p.set_defaults(func=cmd_enroll_batch)

if __name__ == "__main__":
    arguments = parser.parse_args()
    result = arguments.func(arguments)
    sys.exit(0 if result in (None, True) else 1)
