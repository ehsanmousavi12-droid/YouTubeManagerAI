import sqlite3
import threading
import os

DB = r"G:\YouTubeManagerAI\database\sqlite_test.db"
WORKERS = 5
WRITES_PER_WORKER = 100
errors = []

# Initialize database
con = sqlite3.connect(DB)
con.execute("PRAGMA journal_mode=WAL")
con.execute("""
    CREATE TABLE IF NOT EXISTS test_records (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        worker_id INTEGER NOT NULL,
        record_number INTEGER NOT NULL
    )
""")
con.commit()
con.close()

def worker(worker_id):
    try:
        # Each worker gets its own database connection
        db = sqlite3.connect(DB, timeout=30)
        db.execute("PRAGMA busy_timeout=30000")

        for number in range(WRITES_PER_WORKER):
            with db:
                db.execute(
                    "INSERT INTO test_records (worker_id, record_number) VALUES (?, ?)",
                    (worker_id, number)
                )

        db.close()
    except Exception as exc:
        errors.append(f"Worker {worker_id}: {exc}")

threads = [
    threading.Thread(target=worker, args=(i,))
    for i in range(WORKERS)
]

for thread in threads:
    thread.start()

for thread in threads:
    thread.join()

# Verify results
db = sqlite3.connect(DB)
count = db.execute("SELECT COUNT(*) FROM test_records").fetchone()[0]
integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
db.close()

expected = WORKERS * WRITES_PER_WORKER

print("Expected records:", expected)
print("Actual records:", count)
print("Database integrity:", integrity)
print("Worker errors:", errors)

if count == expected and integrity == "ok" and not errors:
    print("\nRESULT: PASS")
else:
    print("\nRESULT: FAIL")
