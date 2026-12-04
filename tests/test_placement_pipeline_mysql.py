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
                if legacy and statement.startswith(("CREATE TABLE IF NOT EXISTS applications", "CREATE TABLE IF NOT EXISTS application_feedback")):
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

    def seed_feedback_scenario(self, status="Shortlisted"):
        self.seed_schema()
        with self.mysql.cursor() as cur:
            cur.execute("INSERT INTO students(usn, name, first_login) VALUES ('FB001','Scorecard Student',0),('FB002','Other Student',0)")
            cur.execute("SELECT id FROM students ORDER BY id")
            student_id, other_id = (row[0] for row in cur.fetchall())
            cur.execute("INSERT INTO companies(company_name,role_title) VALUES ('Interview Demo','Backend intern')")
            company_id = cur.lastrowid
            cur.execute("INSERT INTO applications(student_id,company_id,status) VALUES (%s,%s,%s)", (student_id, company_id, status))
            application_id = cur.lastrowid
            cur.execute("INSERT INTO applications(student_id,company_id,status) VALUES (%s,%s,%s)", (other_id, company_id, status))
            other_application_id = cur.lastrowid
        self.admin.get("/login")
        self.admin.post("/login", data={"username": "admin", "password": "admin123", "csrf_token": self.token(self.admin, "login_csrf_token")})
        other = portal.app.test_client()
        for client, id in ((self.student, student_id), (other, other_id)):
            with client.session_transaction() as session:
                session["student_id"] = id
        return application_id, other_application_id, other

    def feedback_data(self):
        return {
            "technical_skills": "5", "problem_solving": "4", "communication": "3",
            "strengths": "Explained tradeoffs clearly.", "next_steps": "Practice <script>alert(1)</script> case.",
            "csrf_token": self.token(self.admin, "admin_csrf_token"),
        }

    def test_interview_feedback_draft_publish_edit_and_withdraw(self):
        id, _, other = self.seed_feedback_scenario()
        admin_path = f"/applications/{id}/feedback"
        student_path = f"/student/applications/{id}/feedback"
        self.assertIn(b"Add feedback", self.admin.get("/applications").data)
        self.assertEqual(self.admin.get(admin_path).status_code, 200)
        self.assertEqual(self.student.get(admin_path).status_code, 302)
        self.assertEqual(self.admin.get(student_path).status_code, 302)
        self.assertEqual(self.student.get(student_path).status_code, 404)

        data = self.feedback_data()
        r = self.admin.post(admin_path, data=dict(data, revision="0", intent="publish", csrf_token="bad"))
        self.assertEqual(r.status_code, 400)
        r = self.admin.post(admin_path, data=dict(data, revision="0", intent="publish", technical_skills="6"))
        self.assertEqual(r.status_code, 400)
        r = self.admin.post(admin_path, data=dict(data, revision="0", intent="publish", next_steps=" "))
        self.assertIn(b"before publishing", r.data)
        self.assertEqual(r.status_code, 400)
        r = self.admin.post(admin_path, data=dict(data, revision="0", intent="draft", strengths="a"*801))
        self.assertEqual(r.status_code, 400)
        r = self.admin.post(admin_path, data=dict(data, revision="0", intent="draft", next_steps="", communication=""))
        self.assertEqual(r.status_code, 302)
        self.assertIn(b"Continue draft", self.admin.get("/applications").data)
        for client in (self.student, other):
            self.assertEqual(client.get(student_path).status_code, 404)
            self.assertNotIn(b"View interview feedback", client.get("/student_companies").data)

        self.assertEqual(self.admin.post(admin_path, data=dict(data, revision="1", intent="publish")).status_code, 302)
        self.assertIn(b"Edit feedback", self.admin.get("/applications").data)
        r = self.student.get(student_path)
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Explained tradeoffs clearly.", r.data)
        self.assertIn(b"5 / 5", r.data)
        self.assertIn(b"&lt;script&gt;", r.data)
        self.assertNotIn(b"<script>alert(1)</script>", r.data)
        self.assertIn("no-store", r.headers["Cache-Control"])
        self.assertIn(b"View interview feedback", self.student.get("/student_companies").data)
        self.assertNotIn(b"View interview feedback", other.get("/student_companies").data)
        self.assertEqual(other.get(student_path).status_code, 404)
        self.assertEqual(other.post(admin_path, data=dict(data, revision="2", intent="publish")).status_code, 302)

        stale = self.admin.post(admin_path, data=dict(data, revision="1", intent="publish", strengths="Stale revision"))
        self.assertEqual(stale.status_code, 409)
        self.assertNotIn(b"Stale revision", self.student.get(student_path).data)
        self.assertEqual(self.admin.post(admin_path, data=dict(data, revision="2", intent="draft")).status_code, 409)
        self.assertEqual(self.admin.post(admin_path, data=dict(data, revision="2", intent="publish", strengths="Updated notes.")).status_code, 302)
        self.assertIn(b"Updated notes.", self.student.get(student_path).data)
        self.assertEqual(self.admin.post(admin_path, data={"revision":"3", "intent":"withdraw", "csrf_token":data["csrf_token"]}).status_code, 302)
        self.assertEqual(self.student.get(student_path).status_code, 404)
        self.assertNotIn(b"View interview feedback", self.student.get("/student_companies").data)
        self.assertIn(b"Updated notes.", self.admin.get(admin_path).data)

        migrate()
        migrate()
        with self.mysql.cursor() as cur:
            cur.execute("SELECT a.status,f.revision,f.published_at FROM applications a JOIN application_feedback f ON f.application_id=a.id WHERE a.id=%s", (id,))
            self.assertEqual(cur.fetchone(), ("Shortlisted", 4, None))
            cur.execute("DELETE FROM applications WHERE id=%s", (id,))
            cur.execute("SELECT COUNT(*) FROM application_feedback WHERE application_id=%s", (id,))
            self.assertEqual(cur.fetchone()[0], 0)

    def test_unreviewed_application_cannot_get_feedback(self):
        id, other_id, _ = self.seed_feedback_scenario(status="Applied")
        self.assertEqual(self.admin.get(f"/applications/{id}/feedback").status_code, 302)
        self.admin.get("/applications")
        data = self.feedback_data()
        self.assertEqual(self.admin.post(f"/applications/{id}/feedback", data=dict(data, revision="0", intent="publish")).status_code, 302)
        self.assertEqual(self.admin.post(f"/applications/{other_id + 1000}/feedback", data=dict(data, revision="0", intent="publish")).status_code, 404)
        with self.mysql.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM application_feedback")
            self.assertEqual(cur.fetchone()[0], 0)

    def test_feedback_upgrade_preserves_existing_applications(self):
        self.seed_schema()
        with self.mysql.cursor() as cur:
            cur.execute("DROP TABLE application_feedback")
            cur.execute("INSERT INTO students(usn, name) VALUES ('EXIST1','Existing Student')")
            student_id = cur.lastrowid
            cur.execute("INSERT INTO companies(company_name) VALUES ('Existing Drive')")
            company_id = cur.lastrowid
            cur.execute("INSERT INTO applications(student_id,company_id,status) VALUES (%s,%s,'Offered')", (student_id, company_id))
            application_id = cur.lastrowid
        migrate()
        migrate()
        with self.mysql.cursor() as cur:
            cur.execute("SELECT student_id,company_id,status FROM applications WHERE id=%s", (application_id,))
            self.assertEqual(cur.fetchone(), (student_id, company_id, "Offered"))
            cur.execute("SELECT COUNT(*) FROM application_feedback")
            self.assertEqual(cur.fetchone()[0], 0)
