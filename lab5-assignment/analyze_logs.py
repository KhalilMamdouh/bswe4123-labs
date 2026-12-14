"""تحليل سجلات JSON للخدمات والعميل.

أمثلة:
  python analyze_logs.py client.log enrollment.log courses.log
  python analyze_logs.py client.log enrollment.log courses.log --id abc123
"""
import json
import re
import statistics
import sys
from collections import Counter, defaultdict

args = sys.argv[1:]
wanted_id = None
if "--id" in args:
    position = args.index("--id")
    wanted_id = args[position + 1]
    args = args[:position]

lines = []
for path in args:
    with open(path, encoding="utf-8") as file:
        for text in file:
            try:
                lines.append(json.loads(text))
            except json.JSONDecodeError:
                pass
lines.sort(key=lambda entry: entry.get("time", ""))

if wanted_id:
    for entry in lines:
        if entry.get("request_id", "").startswith(wanted_id):
            extra = {key: value for key, value in entry.items()
                     if key not in ("time", "level", "service", "request_id", "message")}
            print(f"{entry['time']} {entry.get('service','-'):<12} {entry.get('level','-'):<7} "
                  f"{entry.get('message','-'):<28} {extra}")
    raise SystemExit

requests = [entry for entry in lines if entry.get("message") == "request"]
print(f"{len(lines)} log lines, {len(requests)} requests\n")
print("Requests by service and status:")
for (service, status), count in sorted(Counter((e.get("service"), e.get("status")) for e in requests).items()):
    print(f" {service:<12} {status} {count}")

times = defaultdict(list)
for entry in requests:
    if "duration_ms" not in entry:
        continue
    path = re.sub(r"/([A-Z]{4}\d{4}|\d+)(?=/|$)", "/{id}", entry.get("path", ""))
    times[(entry.get("service"), entry.get("method"), path)].append(entry["duration_ms"])
print("\nResponse time by service and path (ms):")
for (service, method, path), values in sorted(times.items()):
    p50 = statistics.median(values)
    p95 = statistics.quantiles(values, n=20)[18] if len(values) >= 2 else values[0]
    print(f" {service:<12} {method} {path:<30} count={len(values):>3} p50={p50:>8.1f} p95={p95:>8.1f}")

warnings = Counter(entry.get("message") for entry in lines if entry.get("level") in ("WARNING", "ERROR"))
if warnings:
    print("\nWarnings and errors:")
    for message, count in warnings.most_common():
        print(f" {count:>4} {message}")
