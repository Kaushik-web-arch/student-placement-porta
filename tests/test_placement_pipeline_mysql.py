"""Opt-in end-to-end route tests against a disposable MySQL instance."""

import io
import os
import secrets
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import pymysql

import app as portal
from migrate_placement import migrate

SCHEMA = Path(__file__).resolve().parents[1] / "database" / "schema.sql"


@unittest.skipUnless(os.getenv("PLACEMENT_TEST_MYSQL") == "1", "set PLACEMENT_TEST_MYSQL=1 for a disposable MySQL server")
class PlacementMySQLTests(unittest.TestCase):
    def setUp(self):
        host = os.getenv("DB_HOST", "127.0.0.1")
        if host not in ("127.0.0.1", "localhost", "::1"):
            self.fail("Integration tests must use a local disposable MySQL server.")
        self.name = f"placement_test_{secrets.token_hex(6)}"
        self.mysql = pymysql.connect(host=host, port=int(os.getenv("DB_PORT", "3306")),
                                     user=os.getenv("DB_USER", "root"),
                                     password=os.getenv("DB_PASSWORD", ""), autocommit=True)
        self.addCleanup(self.mysql.close)
        with self.mysql.cursor() as cur:
            cur.execute(f"CREATE DATABASE `{self.name}`")
            cur.execute(f"USE `{self.name}`")
        self.addCleanup(self._drop_test_database)
        options = patch.dict(os.environ, {"DB_NAME": self.name})
        options.start()
        self.addCleanup(options.stop)
        portal.app.config.update(TESTING=True, SECRET_KEY="mysql-integration-test")
        self.admin = portal.app.test_client()
        self.student = portal.app.test_client()

    def _drop_test_database(self):
        with self.mysql.cursor() as cur:
            cur.execute(f"DROP DATABASE `{self.name}`")

    def seed_schema(self, legacy=False):
        sql = SCHEMA.read_text(encoding="utf-8")
        sql = "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))
        with self.mysql.cursor() as cur:
            for statement in filter(None, map(str.strip, sql.split(";"))):
                if statement.startswith(("CREATE DATABASE ", "USE ")):
                    continue
                if legacy and statement.startswith("CREATE TABLE IF NOT EXISTS applications"):
                    continue
                if legacy:
                    for decl in ("cgpa DECIMAL(4,2),", "role_title VARCHAR(120),", "application_deadline DATE,"):
                        statement = statement.replace("    " + decl + "\n", "")
                cur.execute(statement)

    def token(self, client, name):
        with client.session_transaction() as state:
            return state[name]

    def test_the_existing_database_migration_is_repeatable(self):
        self.seed_schema(legacy=True)
        with self.mysql.cursor() as cur:
            cur.execute("INSERT INTO students(usn, name) VALUES ('OLD101','Existing Record')")
        migrate()
        migrate()
        with self.mysql.cursor() as cur:
            cur.execute("SELECT name,cgpa FROM students WHERE usn='OLD101'")
            self.assertEqual(cur.fetchone(), ("Existing Record", None))
            cur.execute("SELECT COUNT(*) FROM applications")
            self.assertEqual(cur.fetchone()[0], 0)

    def test_full_placement_workflow(self):
        self.seed_schema()
        self.assertEqual(self.admin.get("/login").status_code, 200)
        self.assertEqual(self.admin.post("/login", data={"username": "admin", "password": "admin123"}).status_code, 400)
        response = self.admin.post("/login", data={"username": "admin", "password": "admin123",
                                                 "csrf_token": self.token(self.admin, "login_csrf_token")})
        self.assertTrue(response.location.endswith("/dashboard"))
        self.assertEqual(self.admin.get("/upload_students").status_code, 200)
        admin_token = self.token(self.admin, "admin_csrf_token")
        roster = b"USN,Name,Email,Branch,CGPA\nSTU001,Demo Student,student@example.com,CSE,8.20\n"
        response = self.admin.post("/upload_students", data={
            "csrf_token": admin_token, "file": (io.BytesIO(roster), "roster.csv"),
        })
        self.assertEqual(response.status_code, 200)
        with self.mysql.cursor() as cur:
            cur.execute("SELECT id, temporary_password, cgpa FROM students WHERE usn='STU001'")
            student_id, temporary_password, cgpa = cur.fetchone()
        self.assertEqual(str(cgpa), "8.20")

        self.student.get("/student_login")
        response = self.student.post("/student_login", data={"username": "STU001", "password": temporary_password,
                                                            "csrf_token": self.token(self.student, "login_csrf_token")})
        self.assertTrue(response.location.endswith("/change_password"))
        self.student.get("/change_password")
        response = self.student.post("/change_password", data={"new_password": "NewDemoPassword-42",
                                                              "csrf_token": self.token(self.student, "student_csrf_token")})
        self.assertTrue(response.location.endswith("/student_dashboard"))

        form = {"csrf_token": admin_token, "company_name": "Demo Systems", "role_title": "Backend intern",
                "drive_date": (date.today() + timedelta(days=7)).isoformat(),
                "application_deadline": (date.today() + timedelta(days=4)).isoformat(),
                "eligible_branches": "CSE, ECE", "min_cgpa": "8", "description": "A sample technical placement."}
        self.assertEqual(self.admin.post("/add_company", data=form).status_code, 302)
        self.assertEqual(self.admin.post("/add_company", data=dict(form, company_name="Demo Analytics", min_cgpa="9")).status_code, 302)
        with self.mysql.cursor() as cur:
            cur.execute("SELECT id,company_name FROM companies")
            ids = {company: id for id, company in cur.fetchall()}

        opportunities = self.student.get("/student_companies")
        self.assertEqual(opportunities.status_code, 200)
        self.assertIn(b"Demo Systems", opportunities.data)
        self.assertIn(b"Demo Analytics", opportunities.data)
        student_token = self.token(self.student, "student_csrf_token")
        eligible = f"/drives/{ids['Demo Systems']}/apply"
        ineligible = f"/drives/{ids['Demo Analytics']}/apply"
        self.student.post(eligible, data={"csrf_token": "invalid"})
        self.student.post(ineligible, data={"csrf_token": student_token})
        with self.mysql.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM applications")
            self.assertEqual(cur.fetchone()[0], 0)

        self.student.post(eligible, data={"csrf_token": student_token})
        self.student.post(eligible, data={"csrf_token": student_token})
        with self.mysql.cursor() as cur:
            cur.execute("SELECT id,status FROM applications WHERE student_id=%s", (student_id,))
            records = cur.fetchall()
        self.assertEqual(len(records), 1)
        application_id, status = records[0]
        self.assertEqual(status, "Applied")
        self.assertEqual(self.admin.get("/applications").status_code, 200)
        self.assertEqual(self.student.get("/applications").status_code, 302)
        self.admin.post(f"/applications/{application_id}/status", data={"status": "Shortlisted", "csrf_token": admin_token})
        with self.mysql.cursor() as cur:
            cur.execute("SELECT status FROM applications WHERE id=%s", (application_id,))
            self.assertEqual(cur.fetchone()[0], "Shortlisted")
        self.assertEqual(self.admin.get("/applications?status=Shortlisted").status_code, 200)
        self.assertEqual(self.admin.get("/dashboard").status_code, 200)
        self.assertEqual(self.student.get("/student_profile").status_code, 200)

        attendance = f"/mark_attendance/{ids['Demo Systems']}"
        self.assertEqual(self.admin.get(attendance).status_code, 200)
        self.assertEqual(self.admin.post(attendance, data={"csrf_token": admin_token}).status_code, 400)
        form = {"csrf_token": admin_token, str(student_id): "Attended"}
        self.assertEqual(self.admin.post(attendance, data=form).status_code, 302)
        self.assertEqual(self.admin.post(attendance, data=form).status_code, 302)
        with self.mysql.cursor() as cur:
            cur.execute("SELECT status FROM attendance WHERE student_id=%s AND company_id=%s",
                        (student_id, ids["Demo Systems"]))
            self.assertEqual(cur.fetchall(), (("Attended",),))
