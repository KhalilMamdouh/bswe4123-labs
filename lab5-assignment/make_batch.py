"""ينشئ خمسة مقررات وملف CSV ثابتاً للتسجيلات.
الاستخدام: python make_batch.py 40 batch.csv
"""
import random
import subprocess
import sys
from pathlib import Path

count, path = int(sys.argv[1]), sys.argv[2]
script_dir = Path(__file__).resolve().parent
codes = ["BSWE4321", "BSWE4123", "BSWE3311", "BSWE3420", "BSWE2210"]
for code in codes:
    subprocess.run([sys.executable, str(script_dir / "uni.py"), "add-course", code,
                    f"Course {code}", "3", "100"], check=True)

random.seed(4123)
pairs = set()
while len(pairs) < count:
    pairs.add((f"1202{random.randint(0, 99999):05d}", random.choice(codes)))
with open(path, "w", encoding="utf-8") as file:
    file.write("# student_id,course_code\n")
    for student, code in sorted(pairs):
        file.write(f"{student},{code}\n")
print(f"wrote {count} enrollments to {path}")
