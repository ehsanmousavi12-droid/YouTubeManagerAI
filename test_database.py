import os
import sqlite3
import tempfile

from app.database.database import Database


def main():
    with tempfile.TemporaryDirectory() as temp_dir:
        database_path = os.path.join(temp_dir, "database_test.db")
        database = Database(db_path=database_path)

        upload_id = database.create_upload(
            title="YouTube Manager AI Database Test",
            file_path=os.path.join(temp_dir, "fixture.mp4"),
            channel_id="TEST_CHANNEL_ID",
            description="Isolated database regression test",
            privacy="private"
        )

        database.update_upload(
            upload_id,
            status="uploading",
            progress=45
        )

        record = database.get_upload(upload_id)
        assert record is not None
        assert record["title"] == "YouTube Manager AI Database Test"
        assert record["status"] == "uploading"
        assert record["progress"] == 45

        with sqlite3.connect(database_path) as connection:
            integrity = connection.execute(
                "PRAGMA integrity_check"
            ).fetchone()[0]

        assert integrity == "ok"

    print("ALL ISOLATED DATABASE TESTS PASSED")


if __name__ == "__main__":
    main()
