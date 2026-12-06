"""اختبار تحميل الواجب: يرسل 60 طلباً إلى خدمة جدولة الامتحانات.

الاستخدام: python load_test.py
يمكن تغيير ROOM_URL و SCHEDULER_URL عبر متغيرات البيئة.
"""
import os
import statistics
import time
from collections import Counter
from datetime import date, timedelta

import httpx

ROOM_URL = os.getenv("ROOM_URL", "http://127.0.0.1:8001")
SCHEDULER_URL = os.getenv("SCHEDULER_URL", "http://127.0.0.1:8002")


def put_with_retry(client, room_id, payload):
    for _ in range(8):
        try:
            reply = client.put(f"{ROOM_URL}/rooms/{room_id}", json=payload)
            if reply.status_code in (200, 201):
                return
        except httpx.RequestError:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"could not create room {room_id}")


with httpx.Client(timeout=15.0) as client:
    put_with_retry(client, "B205", {"building": "Science", "capacity": 40})
    put_with_retry(client, "B206", {"building": "Engineering", "capacity": 90})
    put_with_retry(client, "B207", {"building": "Arts", "capacity": 150})

    statuses = Counter()
    durations = []
    for index in range(60):
        exam_day = date.today() + timedelta(days=1 + index // 6)
        start = 8 + (index % 6) * 2
        students = 20 + (index % 6) * 20
        body = {
            "exam_id": f"EX-{5000 + index}",
            "course_code": "BSWE4123",
            "day": exam_day.isoformat(),
            "start_hour": start,
            "end_hour": start + 1,
            "students": students,
        }
        started = time.perf_counter()
        try:
            reply = client.post(
                f"{SCHEDULER_URL}/exams",
                json=body,
                headers={"X-Request-ID": f"load-{index + 1:03d}"},
            )
            statuses[reply.status_code] += 1
            durations.append((time.perf_counter() - started) * 1000)
        except httpx.RequestError:
            statuses["connect-error"] += 1

    print(f"sent: {sum(statuses.values())}")
    print("statuses:", dict(sorted(statuses.items(), key=lambda item: str(item[0]))))
    if durations:
        ordered = sorted(durations)
        p50 = statistics.median(ordered)
        p95 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95) - 1)]
        print(f"POST /exams timings: count={len(ordered)} p50={p50:.1f}ms p95={p95:.1f}ms")
    print("لعدّ النجاحات بعد إعادة المحاولة، حلّل LOG_FILE الخاص بخدمة الجدولة.")
