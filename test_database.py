
import sqlite3

from app.database.database import Database


print("1. Initializing database...")
db = Database()
print("PASS: Database initialized")

print("\n2. Creating upload record...")
upload_id = db.create_upload(
    title="YouTube Manager AI Test",
    file_path=r"G:\YouTubeManagerAI\temporary\ffmpeg_test.mp4",
    channel_id="UCXv_ot3E8PGP7-BOpqDJwSA",
    description="Database integration test",
    privacy="private"
)
print("PASS: Record created. ID:", upload_id)

print("\n3. Updating upload record...")
db.update_upload(
    upload_id,
    status="uploading",
    progress=45
)
print("PASS: Record updated")

print("\n4. Retrieving upload record...")
record = db.get_upload(upload_id)

print("Title:", record["title"])
print("Status:", record["status"])
print("Progress:", record["progress"])

print("\n5. Checking database integrity...")
connection = sqlite3.connect(db.db_path)

integrity = connection.execute(
    "PRAGMA integrity_check"
).fetchone()[0]

connection.close()

print("Integrity:", integrity)

if record["status"] == "uploading" and integrity == "ok":
    print("\nALL DATABASE TESTS PASSED")
else:
    print("\nTEST FAILED")
