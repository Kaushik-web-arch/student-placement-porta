"""Add Placement Studio fields to an existing database without replacing old rows."""

from pathlib import Path
from app import get_db_connection


def migrate():
    columns = (
        ("students", "cgpa", "DECIMAL(4,2) NULL"),
        ("companies", "role_title", "VARCHAR(120) NULL"),
        ("companies", "application_deadline", "DATE NULL"),
    )
    schema = (Path(__file__).parent / "database" / "schema.sql").read_text(encoding="utf-8")
    with get_db_connection() as conn, conn.cursor() as cursor:
        for table, field, definition in columns:
            cursor.execute("""
                SELECT 1 FROM information_schema.COLUMNS
                WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s AND COLUMN_NAME=%s
            """, (table, field))
            if cursor.fetchone() is None:
                cursor.execute(f"ALTER TABLE `{table}` ADD COLUMN `{field}` {definition}")
        for table in ("applications", "application_feedback"):
            start = f"CREATE TABLE IF NOT EXISTS {table} ("
            definition = schema.split(start, 1)[1].split(";", 1)[0]
            cursor.execute(start + definition)
        conn.commit()
    print("Placement Studio schema is ready.")


if __name__ == "__main__":
    migrate()
