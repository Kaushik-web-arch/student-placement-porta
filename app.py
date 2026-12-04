"""Student Placement Portal.

Portfolio maintainer: Kaushik Santhosh
"""

from flask import Flask, abort, render_template, request, redirect, session, flash, url_for
import pymysql
import pandas as pd
import string
import os
import secrets
from datetime import date
from dotenv import load_dotenv
from zipfile import BadZipFile
from xlrd import XLRDError
from werkzeug.security import check_password_hash, generate_password_hash
from interview_feedback import FEEDBACK_LIMIT, RATING_FIELDS, TEXT_FIELDS, parse_feedback
from placement_rules import APPLICATION_STATUSES, drive_details, evaluate_fit, parse_cgpa

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY") or secrets.token_hex(32)
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

UPLOAD_FOLDER = "uploads"
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
COMPANY_LOGO_FOLDER = "uploads/company_logos"
JD_FOLDER = "uploads/job_descriptions"

app.config["COMPANY_LOGO_FOLDER"] = COMPANY_LOGO_FOLDER
app.config["JD_FOLDER"] = JD_FOLDER

for folder in (UPLOAD_FOLDER, COMPANY_LOGO_FOLDER, JD_FOLDER):
    os.makedirs(folder, exist_ok=True)

def get_db_connection():
    return pymysql.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER", "root"),
        password=os.getenv("DB_PASSWORD", ""),
        database=os.getenv("DB_NAME", "placement_portal")
    )


def ensure_student_admin_columns(conn):
    """Add the temporary-password column to an existing local database once."""
    cur = conn.cursor()
    cur.execute("""
        SELECT COUNT(*)
        FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA=%s
          AND TABLE_NAME='students'
          AND COLUMN_NAME='temporary_password'
    """, (os.getenv("DB_NAME", "placement_portal"),))

    if cur.fetchone()[0] == 0:
        cur.execute("""
            ALTER TABLE students
            ADD COLUMN temporary_password VARCHAR(255) NULL
            AFTER password
        """)
        conn.commit()


def admin_csrf_token():
    """Return the per-session token used by admin POST actions."""
    if "admin_csrf_token" not in session:
        session["admin_csrf_token"] = secrets.token_urlsafe(32)
    return session["admin_csrf_token"]


def has_csrf_token(key):
    submitted = request.form.get("csrf_token", "")
    expected = session.get(key, "")
    return bool(submitted and expected) and secrets.compare_digest(submitted.encode(), expected.encode())


def valid_admin_csrf():
    return has_csrf_token("admin_csrf_token")


def login_csrf_token():
    if "login_csrf_token" not in session:
        session["login_csrf_token"] = secrets.token_urlsafe(32)
    return session["login_csrf_token"]


@app.after_request
def prevent_private_caching(response):
    if any(key in session for key in ("admin", "student", "student_id", "login_csrf_token")):
        response.cache_control.no_store = True
    return response


def end_deleted_student_session():
    """End an old browser session after its student account is deleted."""
    session.pop("student", None)
    session.pop("student_id", None)
    session.pop("student_csrf_token", None)
    flash("This student account is no longer available.", "warning")
    return redirect("/student_login")


def get_session_student(cur):
    """Load the current student by stable ID so profile edits stay synchronized."""
    student_id = session.get("student_id")

    if student_id:
        cur.execute("SELECT * FROM students WHERE id=%s", (student_id,))
    else:
        cur.execute("SELECT * FROM students WHERE usn=%s", (session.get("student"),))

    student = cur.fetchone()
    if student:
        session["student_id"] = student["id"]
        session["student"] = student["usn"]
    return student


def refresh_student_attendance_totals(cur, *, preserve_restrictions=False):
    """Keep missed-drive counts and eligibility aligned with attendance rows."""
    preserve = "s.debarred" if preserve_restrictions else "0"
    cur.execute(f"""
        UPDATE students AS s
        LEFT JOIN (
            SELECT student_id, COUNT(*) AS missed
            FROM attendance
            WHERE status='Missed'
            GROUP BY student_id
        ) AS totals ON totals.student_id=s.id
        SET s.missed_companies=COALESCE(totals.missed, 0),
            s.debarred=CASE WHEN COALESCE(totals.missed, 0) >= 5 THEN 1 ELSE {preserve} END
    """)


def password_matches(stored_password, entered_password):
    """Support secure hashes while allowing a one-time legacy DB migration."""
    if not stored_password:
        return False
    if stored_password.startswith(("scrypt:", "pbkdf2:")):
        return check_password_hash(stored_password, entered_password)
    return secrets.compare_digest(stored_password.encode(), entered_password.encode())


def generate_password():
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(12))


@app.route("/")
def home():
    return render_template("home.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        if not has_csrf_token("login_csrf_token"):
            flash("Refresh the sign-in page and try again.", "warning")
            return render_template("login.html", login_csrf_token=login_csrf_token()), 400
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        with get_db_connection() as conn, conn.cursor(pymysql.cursors.DictCursor) as cur:
            cur.execute("SELECT * FROM admins WHERE username=%s", (username,))
            admin = cur.fetchone()

        if admin and password_matches(admin["password"], password):
            session.pop("login_csrf_token", None)
            session.pop("admin_csrf_token", None)
            session["admin"] = admin["username"]
            return redirect("/dashboard")
        flash("Invalid credentials.", "danger")
    return render_template("login.html", login_csrf_token=login_csrf_token())


@app.route("/dashboard")
def dashboard():
    if "admin" not in session:
        return redirect("/login")

    with get_db_connection() as conn, conn.cursor(pymysql.cursors.DictCursor) as cur:
        cur.execute("""
            SELECT COUNT(*) AS total, COALESCE(SUM(debarred=1), 0) AS debarred
            FROM students
        """)
        student_counts = cur.fetchone()
        cur.execute("SELECT COUNT(*) AS total FROM companies")
        company_count = cur.fetchone()["total"]
        cur.execute("""
            SELECT id, company_name, role_title, drive_date
            FROM companies WHERE drive_date >= %s AND attendance_marked=0
            ORDER BY drive_date, id LIMIT 5
        """, (date.today(),))
        upcoming = cur.fetchall()
        pipeline = application_counts(cur)

    return render_template(
        "dashboard.html", students=student_counts["total"], companies=company_count,
        debarred=student_counts["debarred"], upcoming=upcoming, pipeline=pipeline,
    )


@app.route("/students")
def students():

    if "admin" not in session:
        return redirect("/login")

    conn = get_db_connection()
    ensure_student_admin_columns(conn)
    cur = conn.cursor(pymysql.cursors.DictCursor)

    # Student List
    cur.execute("""
        SELECT *
        FROM students
        ORDER BY usn
    """)

    students = cur.fetchall()

    # Build tracker for every student
    for student in students:

        cur.execute("""
            SELECT status
            FROM attendance
            WHERE student_id=%s
            ORDER BY company_id DESC
            LIMIT 5
        """, (student["id"],))

        attendance = cur.fetchall()

        attendance = list(attendance)

        attendance.reverse()

        tracker = []

        for row in attendance:
            tracker.append(row["status"])

        student["tracker"] = tracker

        student["tracker"] = tracker

    # Total Students
    cur.execute("""
        SELECT COUNT(*) AS total
        FROM students
    """)
    total_students = cur.fetchone()["total"]

    # Active Students
    cur.execute("""
        SELECT COUNT(*) AS total
        FROM students
        WHERE debarred=0
    """)
    active_students = cur.fetchone()["total"]

    # Debarred Students
    cur.execute("""
        SELECT COUNT(*) AS total
        FROM students
        WHERE debarred=1
    """)
    debarred_students = cur.fetchone()["total"]

    # Latest Placement Drive
    cur.execute("""
        SELECT company_name
        FROM companies
        ORDER BY drive_date DESC
        LIMIT 1
    """)
    drive = cur.fetchone()

    conn.close()

    return render_template(
        "students.html",
        students=students,
        total_students=total_students,
        active_students=active_students,
        debarred_students=debarred_students,
        drive=drive,
        csrf_token=admin_csrf_token()
    )


@app.route("/reset_student_password/<int:student_id>", methods=["POST"])
def reset_student_password(student_id):
    if "admin" not in session:
        return redirect("/login")

    if not valid_admin_csrf():
        flash("The request expired. Please try again.", "danger")
        return redirect("/students")

    conn = get_db_connection()
    ensure_student_admin_columns(conn)
    cur = conn.cursor(pymysql.cursors.DictCursor)
    cur.execute("SELECT id, name FROM students WHERE id=%s", (student_id,))
    student = cur.fetchone()

    if not student:
        conn.close()
        flash("Student not found.", "warning")
        return redirect("/students")

    temporary_password = generate_password()
    cur.execute("""
        UPDATE students
        SET password=%s,
            temporary_password=%s,
            first_login=1
        WHERE id=%s
    """, (
        generate_password_hash(temporary_password),
        temporary_password,
        student_id,
    ))
    conn.commit()
    conn.close()

    flash(f"Temporary password reset for {student['name']}.", "success")
    return redirect("/students")


@app.route("/delete_student/<int:student_id>", methods=["POST"])
def delete_student(student_id):
    if "admin" not in session:
        return redirect("/login")

    if not valid_admin_csrf():
        flash("The request expired. Please try again.", "danger")
        return redirect("/students")

    conn = get_db_connection()
    cur = conn.cursor(pymysql.cursors.DictCursor)
    cur.execute("SELECT id, name, usn FROM students WHERE id=%s", (student_id,))
    student = cur.fetchone()

    if not student:
        conn.close()
        flash("Student not found.", "warning")
        return redirect("/students")

    cur.execute("DELETE FROM students WHERE id=%s", (student_id,))
    conn.commit()
    conn.close()

    flash(f"{student['name']} ({student['usn']}) was deleted.", "success")
    return redirect("/students")

@app.route("/student/<int:id>")
def admin_student_profile(id):

    if "admin" not in session:
        return redirect("/login")

    conn = get_db_connection()
    cur = conn.cursor(pymysql.cursors.DictCursor)

    cur.execute("""
        SELECT *
        FROM students
        WHERE id=%s
    """,(id,))

    student=cur.fetchone()

    cur.execute("""
        SELECT
            companies.company_name,
            companies.drive_date,
            attendance.status
        FROM attendance

        JOIN companies
        ON attendance.company_id=companies.id

        WHERE attendance.student_id=%s

        ORDER BY companies.drive_date DESC
    """,(id,))

    history=cur.fetchall()

    conn.close()

    return render_template(
        "admin_student_profile.html",
        student=student,
        history=history
    )


@app.route("/edit_student/<int:student_id>", methods=["GET", "POST"])
def edit_student(student_id):
    if "admin" not in session:
        return redirect("/login")

    conn = get_db_connection()
    cur = conn.cursor(pymysql.cursors.DictCursor)
    cur.execute("SELECT * FROM students WHERE id=%s", (student_id,))
    student = cur.fetchone()

    if not student:
        conn.close()
        flash("Student not found.", "warning")
        return redirect("/students")

    if request.method == "POST":
        if not valid_admin_csrf():
            conn.close()
            flash("The request expired. Please try again.", "danger")
            return redirect(f"/edit_student/{student_id}")

        usn = request.form.get("usn", "").strip().upper()
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip()
        branch = request.form.get("branch", "").strip().upper()
        debarred = 1 if request.form.get("status") == "debarred" else 0

        try:
            cgpa = parse_cgpa(request.form.get("cgpa"))
        except ValueError as error:
            conn.close()
            flash(str(error), "warning")
            return redirect(f"/edit_student/{student_id}")

        if not all((usn, name, email, branch)):
            conn.close()
            flash("USN, name, email and branch are required.", "warning")
            return redirect(f"/edit_student/{student_id}")

        try:
            cur.execute("""
                UPDATE students
                SET usn=%s,
                    username=%s,
                    name=%s,
                    email=%s,
                    branch=%s,
                    debarred=%s
                WHERE id=%s
            """, (usn, usn, name, email, branch, debarred, student_id))
            if "cgpa" in request.form:
                cur.execute("UPDATE students SET cgpa=%s WHERE id=%s", (cgpa, student_id))
            conn.commit()
        except pymysql.err.IntegrityError:
            conn.rollback()
            conn.close()
            flash("That USN is already assigned to another student.", "danger")
            return redirect(f"/edit_student/{student_id}")

        conn.close()
        flash("Student details updated successfully.", "success")
        return redirect(f"/student/{student_id}")

    conn.close()
    return render_template(
        "edit_student.html",
        student=student,
        csrf_token=admin_csrf_token(),
    )

@app.route("/upload_students", methods=["GET", "POST"])
def upload_students():
    if "admin" not in session:
        return redirect("/login")
    if request.method == "GET":
        return render_template("upload_students.html", csrf_token=admin_csrf_token())

    if not valid_admin_csrf():
        flash("The request expired. Refresh the page and try again.", "warning")
        return redirect("/upload_students")

    file = request.files.get("file")
    if not file or not file.filename:
        flash("Choose a spreadsheet or CSV to upload.", "warning")
        return redirect("/upload_students")
    extension = os.path.splitext(file.filename)[1].lower()
    if extension not in {".xlsx", ".xls", ".csv"}:
        flash("Only .xlsx, .xls, or .csv files are supported.", "danger")
        return redirect("/upload_students")

    try:
        if extension == ".csv":
            data = pd.read_csv(file.stream, dtype=str, keep_default_na=False)
        else:
            data = pd.read_excel(file.stream, dtype=str, keep_default_na=False,
                                 engine="openpyxl" if extension == ".xlsx" else "xlrd")
    except (ValueError, OSError, ImportError, BadZipFile, XLRDError):
        flash("That spreadsheet couldn't be read. Check its format and try again.", "danger")
        return redirect("/upload_students")

    data.columns = data.columns.str.strip()
    required = {"USN", "Name", "Email", "Branch"}
    if missing := required.difference(data.columns):
        flash("Missing columns: " + ", ".join(sorted(missing)), "danger")
        return redirect("/upload_students")
    if data.empty or len(data) > 500:
        flash("Upload between 1 and 500 student rows at a time.", "warning")
        return redirect("/upload_students")

    candidates = []
    for line, row in enumerate(data.to_dict("records"), start=2):
        usn, name, email, branch = (row[key].strip() for key in ("USN", "Name", "Email", "Branch"))
        try:
            cgpa = parse_cgpa(row.get("CGPA"))
        except ValueError as error:
            flash(f"Row {line}: {error}", "warning")
            return redirect("/upload_students")
        if not (0 < len(usn) <= 30 and 0 < len(name) <= 100 and
                0 < len(branch) <= 50 and 0 < len(email) <= 100 and "@" in email):
            flash(f"Row {line}: enter a USN, name, email, and branch.", "warning")
            return redirect("/upload_students")
        candidates.append((usn.upper(), name, email, branch.upper(), cgpa))

    credentials = []
    duplicates = 0
    with get_db_connection() as conn, conn.cursor() as cur:
        ensure_student_admin_columns(conn)
        for usn, name, email, branch, cgpa in candidates:
            temporary_password = generate_password()
            try:
                cur.execute("""
                    INSERT INTO students (usn, username, name, email, branch, cgpa, password, temporary_password)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                """, (usn, usn, name, email, branch, cgpa,
                      generate_password_hash(temporary_password), temporary_password))
            except pymysql.err.IntegrityError as error:
                if not error.args or error.args[0] != 1062:
                    raise
                duplicates += 1
                continue
            credentials.append({"usn": usn, "name": name, "temporary_password": temporary_password})
        conn.commit()
    if duplicates:
        flash(f"Skipped {duplicates} existing or duplicate student record(s).", "info")
    return render_template("upload_result.html", credentials=credentials)


@app.route("/student_login", methods=["GET", "POST"])
def student_login():
    if request.method == "POST":
        if not has_csrf_token("login_csrf_token"):
            flash("Refresh the sign-in page and try again.", "warning")
            return render_template("student_login.html", login_csrf_token=login_csrf_token()), 400
        username = request.form.get("username", "").strip().upper()
        password = request.form.get("password", "")
        with get_db_connection() as conn, conn.cursor(pymysql.cursors.DictCursor) as cur:
            cur.execute(
                "SELECT id, usn, username, password, first_login FROM students WHERE username=%s",
                (username,),
            )
            student = cur.fetchone()

        if student and password_matches(student["password"], password):
            session.pop("login_csrf_token", None)
            session.pop("student_csrf_token", None)
            session["student_id"] = student["id"]
            session["student"] = student["usn"]
            return redirect("/change_password" if student["first_login"] else "/student_dashboard")
        flash("Invalid credentials.", "danger")
    return render_template("student_login.html", login_csrf_token=login_csrf_token())


@app.route("/student_logout")
def student_logout():

    # Remove student session only
    session.pop("student", None)
    session.pop("student_id", None)
    session.pop("student_csrf_token", None)

    flash("Logged out successfully!", "success")

    return redirect("/")

@app.route("/change_password", methods=["GET", "POST"])
def change_password():
    if "student" not in session and "student_id" not in session:
        return redirect("/student_login")
    if request.method == "POST":
        if not has_csrf_token("student_csrf_token"):
            flash("Refresh the password form and try again.", "warning")
            return render_template("change_password.html", csrf_token=student_csrf_token()), 400
        new_password = request.form.get("new_password", "")
        if not 8 <= len(new_password) <= 128 or not new_password.strip():
            flash("Choose a password between 8 and 128 characters.", "warning")
            return render_template("change_password.html", csrf_token=student_csrf_token()), 400

        with get_db_connection() as conn, conn.cursor(pymysql.cursors.DictCursor) as cur:
            ensure_student_admin_columns(conn)
            student = get_session_student(cur)
            if not student:
                return end_deleted_student_session()
            cur.execute("""
                UPDATE students SET password=%s, first_login=0, temporary_password=NULL WHERE id=%s
            """, (generate_password_hash(new_password), student["id"]))
            conn.commit()
        session.pop("student_csrf_token", None)
        return redirect("/student_dashboard")
    return render_template("change_password.html", csrf_token=student_csrf_token())


@app.route("/student_dashboard")
def student_dashboard():

    if "student" not in session and "student_id" not in session:
        return redirect("/student_login")

    conn = get_db_connection()
    cur = conn.cursor(pymysql.cursors.DictCursor)

    student = get_session_student(cur)

    if not student:
        conn.close()
        return end_deleted_student_session()

    progress = student["missed_companies"] * 20

    # Attendance History
    cur.execute("""
        SELECT
            companies.company_name,
            companies.drive_date,
            attendance.status
        FROM attendance

        INNER JOIN companies
        ON attendance.company_id = companies.id

        WHERE attendance.student_id=%s

        ORDER BY companies.drive_date DESC
    """, (student["id"],))

    history = cur.fetchall()

    # ==========================
    # Latest 5 Attendance Tracker
    # ==========================

    cur.execute("""
        SELECT status
        FROM attendance
        WHERE student_id=%s
        ORDER BY company_id DESC
        LIMIT 5
    """, (student["id"],))

    attendance = cur.fetchall()

    tracker = []

    for row in attendance:
        tracker.append(row["status"])

    tracker.reverse()

    conn.close()

    return render_template(
        "student_dashboard.html",
        student=student,
        history=history,
        tracker=tracker,
        progress=progress
    )

def student_csrf_token():
    if "student_csrf_token" not in session:
        session["student_csrf_token"] = secrets.token_urlsafe(32)
    return session["student_csrf_token"]


def application_counts(cur):
    cur.execute("SELECT status, COUNT(*) AS total FROM applications GROUP BY status")
    counts = dict.fromkeys(APPLICATION_STATUSES, 0)
    counts.update((row["status"], row["total"]) for row in cur.fetchall())
    return counts


@app.route("/student_companies")
def student_companies():
    if "student" not in session and "student_id" not in session:
        return redirect("/student_login")

    today = date.today()
    with get_db_connection() as conn, conn.cursor(pymysql.cursors.DictCursor) as cur:
        student = get_session_student(cur)
        if not student:
            return end_deleted_student_session()
        cur.execute("""
            SELECT companies.*, attendance.status AS attendance_status,
                   applications.status AS application_status,
                   f.application_id AS published_feedback_id
            FROM companies
            LEFT JOIN attendance ON attendance.id=(
                SELECT MAX(latest.id) FROM attendance AS latest
                WHERE latest.company_id=companies.id AND latest.student_id=%s
            )
            LEFT JOIN applications ON companies.id=applications.company_id AND applications.student_id=%s
            LEFT JOIN application_feedback AS f ON f.application_id=applications.id AND f.published_at IS NOT NULL
            ORDER BY (companies.drive_date IS NULL), (companies.drive_date < %s),
                     companies.drive_date ASC, companies.id ASC
        """, (student["id"], student["id"], today))
        companies = cur.fetchall()

    for company in companies:
        company["application_deadline"] = company.get("application_deadline") or company.get("drive_date")
        company["fit"] = evaluate_fit(student, company, today)
        company["application_status"] = company.get("application_status")

    return render_template(
        "student_companies.html", companies=companies, student=student, today=today,
        csrf_token=student_csrf_token(),
    )


@app.post("/drives/<int:company_id>/apply")
def apply_to_drive(company_id):
    if "student" not in session and "student_id" not in session:
        return redirect("/student_login")
    if not has_csrf_token("student_csrf_token"):
        flash("The request expired. Refresh the page and try again.", "warning")
        return redirect("/student_companies")

    with get_db_connection() as conn, conn.cursor(pymysql.cursors.DictCursor) as cur:
        student = get_session_student(cur)
        if not student:
            return end_deleted_student_session()

        cur.execute("SELECT * FROM companies WHERE id=%s FOR UPDATE", (company_id,))
        drive = cur.fetchone()
        if not drive:
            flash("That drive is no longer available.", "warning")
            return redirect("/student_companies")

        cur.execute("SELECT id FROM applications WHERE student_id=%s AND company_id=%s", (student["id"], company_id))
        if cur.fetchone():
            flash("You already applied to this drive.", "info")
            return redirect("/student_companies")

        fit = evaluate_fit(student, drive, date.today())
        if not fit["can_apply"]:
            flash(fit["reasons"][0], "warning")
            return redirect("/student_companies")

        try:
            cur.execute("INSERT INTO applications (student_id, company_id) VALUES (%s, %s)", (student["id"], company_id))
            conn.commit()
        except pymysql.err.IntegrityError as error:
            conn.rollback()
            if not error.args or error.args[0] != 1062:
                raise
            flash("You already applied to this drive.", "info")
            return redirect("/student_companies")

    flash("Application submitted. You can track it here.", "success")
    return redirect("/student_companies")


@app.get("/applications")
def applications():
    if "admin" not in session:
        return redirect("/login")
    status_filter = request.args.get("status", "")
    if status_filter not in APPLICATION_STATUSES:
        status_filter = ""
    with get_db_connection() as conn, conn.cursor(pymysql.cursors.DictCursor) as cur:
        status_counts = application_counts(cur)
        query = """
            SELECT a.id, a.status, a.applied_at, a.updated_at,
                   s.name AS student_name, s.usn, s.branch, c.company_name, c.role_title,
                   f.application_id AS feedback_id, f.published_at AS feedback_published_at
            FROM applications AS a
            LEFT JOIN application_feedback AS f ON f.application_id=a.id
            JOIN students AS s ON a.student_id=s.id
            JOIN companies AS c ON a.company_id=c.id
        """
        if status_filter:
            cur.execute(query + " WHERE a.status=%s ORDER BY a.updated_at DESC, a.id DESC", (status_filter,))
        else:
            cur.execute(query + " ORDER BY a.updated_at DESC, a.id DESC")
        rows = cur.fetchall()

    return render_template(
        "applications.html", applications=rows, status_counts=status_counts,
        statuses=APPLICATION_STATUSES, status_filter=status_filter, csrf_token=admin_csrf_token(),
    )


@app.post("/applications/<int:application_id>/status")
def update_application_status(application_id):
    if "admin" not in session:
        return redirect("/login")
    status = request.form.get("status", "")
    status_filter = request.form.get("status_filter", "")
    location = url_for("applications", **({"status": status_filter} if status_filter in APPLICATION_STATUSES else {}))
    if not valid_admin_csrf() or status not in APPLICATION_STATUSES:
        flash("Use a valid application status and try again.", "warning")
        return redirect(location)

    with get_db_connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT status FROM applications WHERE id=%s FOR UPDATE", (application_id,))
        existing = cur.fetchone()
        if not existing:
            flash("That application no longer exists.", "warning")
            return redirect(location)
        if existing[0] != status:
            cur.execute("UPDATE applications SET status=%s WHERE id=%s", (status, application_id))
            conn.commit()
    flash("Application status saved.", "success")
    return redirect(location)


@app.route("/applications/<int:application_id>/feedback", methods=["GET", "POST"])
def edit_interview_feedback(application_id):
    if "admin" not in session:
        return redirect("/login")
    if request.method == "POST" and not valid_admin_csrf():
        abort(400, "Refresh the feedback form and try again.")

    def view(application, feedback, *, submitted=None, error=None, status=200):
        return render_template(
            "interview_feedback_admin.html",
            application=application, feedback=feedback or {}, values=submitted if submitted is not None else feedback or {},
            rating_fields=RATING_FIELDS, text_fields=TEXT_FIELDS, limit=FEEDBACK_LIMIT,
            csrf_token=admin_csrf_token(), error=error,
        ), status

    with get_db_connection() as conn, conn.cursor(pymysql.cursors.DictCursor) as cur:
        # The same application lock serializes status adjustments and scorecard writes.
        if request.method == "POST":
            cur.execute("SELECT id FROM applications WHERE id=%s FOR UPDATE", (application_id,))
            if cur.fetchone() is None:
                abort(404)
        cur.execute("""
            SELECT a.id, a.status, s.name AS student_name, s.usn, c.company_name, c.role_title
            FROM applications AS a
            JOIN students AS s ON s.id=a.student_id
            JOIN companies AS c ON c.id=a.company_id
            WHERE a.id=%s
        """, (application_id,))
        application = cur.fetchone()
        if application is None:
            abort(404)
        cur.execute("SELECT * FROM application_feedback WHERE application_id=%s", (application_id,))
        feedback = cur.fetchone()
        if application["status"] == "Applied" and feedback is None:
            flash("Review the application before adding interview feedback.", "info")
            return redirect(url_for("applications"))
        if request.method == "GET":
            return view(application, feedback)

        intent = request.form.get("intent")
        if intent not in {"draft", "publish", "withdraw"}:
            abort(400)
        revision = feedback["revision"] if feedback else 0
        if request.form.get("revision") != str(revision):
            return view(application, feedback, error="This scorecard has changed. The latest version is shown below; review it before saving.", status=409)

        if intent == "withdraw":
            if not feedback or not feedback["published_at"]:
                abort(409)
            cur.execute("""
                UPDATE application_feedback
                SET published_at=NULL, revision=revision+1
                WHERE application_id=%s
            """, (application_id,))
            notice = "Feedback withdrawn. Your saved scorecard is now a private draft."
        else:
            if intent == "draft" and feedback and feedback["published_at"]:
                abort(409, "Withdraw the published scorecard before saving it as a draft.")
            try:
                values = parse_feedback(request.form, publish=intent == "publish")
            except ValueError as exc:
                return view(application, feedback, submitted=request.form, error=str(exc), status=400)
            payload = (
                application_id, values["technical_skills"], values["problem_solving"],
                values["communication"], values["strengths"], values["next_steps"], intent == "publish",
            )
            cur.execute("""
                INSERT INTO application_feedback
                    (application_id, technical_skills, problem_solving, communication, strengths, next_steps, published_at)
                VALUES (%s, %s, %s, %s, %s, %s, IF(%s, NOW(), NULL)) AS incoming
                ON DUPLICATE KEY UPDATE
                    technical_skills=incoming.technical_skills, problem_solving=incoming.problem_solving,
                    communication=incoming.communication, strengths=incoming.strengths, next_steps=incoming.next_steps,
                    published_at=incoming.published_at, revision=application_feedback.revision+1
            """, payload)
            notice = "Feedback published to this student." if intent == "publish" else "Private draft saved. The student cannot see it."
        conn.commit()

    flash(notice, "success")
    return redirect(url_for("edit_interview_feedback", application_id=application_id))


@app.get("/student/applications/<int:application_id>/feedback")
def student_interview_feedback(application_id):
    if "student" not in session and "student_id" not in session:
        return redirect("/student_login")
    with get_db_connection() as conn, conn.cursor(pymysql.cursors.DictCursor) as cur:
        student = get_session_student(cur)
        if not student:
            return end_deleted_student_session()
        if student["first_login"]:
            return redirect(url_for("change_password"))
        cur.execute("""
            SELECT f.technical_skills, f.problem_solving, f.communication,
                   f.strengths, f.next_steps, f.published_at, c.company_name, c.role_title
            FROM application_feedback AS f
            JOIN applications AS a ON a.id=f.application_id
            JOIN companies AS c ON c.id=a.company_id
            WHERE a.id=%s AND a.student_id=%s AND f.published_at IS NOT NULL
        """, (application_id, student["id"]))
        feedback = cur.fetchone()
    if feedback is None:
        abort(404)
    return render_template("interview_feedback_student.html", feedback=feedback, rating_fields=RATING_FIELDS)


@app.route("/student_profile")
def student_profile():

    if "student" not in session and "student_id" not in session:
        return redirect("/student_login")

    conn = get_db_connection()
    cur = conn.cursor(pymysql.cursors.DictCursor)

    student = get_session_student(cur)

    if not student:
        conn.close()
        return end_deleted_student_session()

    # Placement History
    cur.execute("""
        SELECT
            companies.company_name,
            companies.drive_date,
            attendance.status
        FROM attendance

        INNER JOIN companies
        ON attendance.company_id = companies.id

        WHERE attendance.student_id=%s

        ORDER BY companies.drive_date DESC
    """, (student["id"],))

    history = cur.fetchall()

    conn.close()

    return render_template(
        "student_profile.html",
        student=student,
        history=history
    )

@app.route("/add_company", methods=["GET", "POST"])
def add_company():
    if "admin" not in session:
        return redirect("/login")
    if request.method == "POST":
        if not valid_admin_csrf():
            flash("The request expired. Please try again.", "danger")
            return redirect("/add_company")
        try:
            values = drive_details(request.form)
        except ValueError as error:
            flash(str(error), "warning")
            return render_template("add_company.html", company=request.form, csrf_token=admin_csrf_token()), 400

        with get_db_connection() as conn, conn.cursor() as cur:
            cur.execute("""
                INSERT INTO companies (company_name, drive_date, role_title, description,
                                       eligible_branches, min_cgpa, application_deadline)
                VALUES (%s,%s,%s,%s,%s,%s,%s)
            """, values)
            conn.commit()

        flash("Placement drive created.", "success")
        return redirect("/companies")
    return render_template("add_company.html", company={}, csrf_token=admin_csrf_token())


@app.route("/edit_company/<int:id>", methods=["GET", "POST"])
def edit_company(id):
    if "admin" not in session:
        return redirect("/login")

    with get_db_connection() as conn, conn.cursor(pymysql.cursors.DictCursor) as cur:
        cur.execute("SELECT * FROM companies WHERE id=%s", (id,))
        company = cur.fetchone()
        if not company:
            flash("Placement drive not found.", "warning")
            return redirect("/companies")
        if request.method == "POST":
            if not valid_admin_csrf():
                flash("The request expired. Please try again.", "danger")
                return redirect(f"/edit_company/{id}")
            try:
                values = drive_details(request.form)
            except ValueError as error:
                flash(str(error), "warning")
                return render_template("edit_company.html", company=dict(request.form, id=id), csrf_token=admin_csrf_token()), 400

            cur.execute("""
                UPDATE companies SET company_name=%s, drive_date=%s, role_title=%s,
                    description=%s, eligible_branches=%s, min_cgpa=%s, application_deadline=%s
                WHERE id=%s
            """, (*values, id))
            conn.commit()
            flash("Placement drive updated.", "success")
            return redirect("/companies")

    return render_template("edit_company.html", company=company, csrf_token=admin_csrf_token())


@app.route("/delete_company/<int:id>", methods=["POST"])
def delete_company(id):

    if "admin" not in session:
        return redirect("/login")

    if not valid_admin_csrf():
        flash("The request expired. Please try again.", "danger")
        return redirect("/companies")

    conn = get_db_connection()
    cur = conn.cursor(pymysql.cursors.DictCursor)
    cur.execute("SELECT id, company_name FROM companies WHERE id=%s", (id,))
    company = cur.fetchone()

    if not company:
        conn.close()
        flash("Placement drive not found.", "warning")
        return redirect("/companies")

    cur.execute("DELETE FROM companies WHERE id=%s", (id,))
    refresh_student_attendance_totals(cur)
    conn.commit()
    conn.close()

    flash(f"{company['company_name']} and its attendance records were deleted.", "success")

    return redirect("/companies")

@app.route("/companies")
def companies():

    if "admin" not in session:
        return redirect("/login")

    conn = get_db_connection()

    # IMPORTANT: This returns rows as dictionaries
    cur = conn.cursor(pymysql.cursors.DictCursor)

    cur.execute("""
    SELECT
        id,
        company_name,
        drive_date,
        attendance_marked,

        CASE
            WHEN drive_date < CURDATE()
            THEN 'Completed'
            ELSE 'Upcoming'
        END AS drive_status

    FROM companies

    ORDER BY drive_date DESC
""")

    companies = cur.fetchall()

    conn.close()

    return render_template(
        "companies.html",
        companies=companies,
        csrf_token=admin_csrf_token()
    )

@app.route("/attendance")
def attendance():

    if "admin" not in session:
        return redirect("/login")

    conn = get_db_connection()
    cur = conn.cursor(pymysql.cursors.DictCursor)

    cur.execute("""
        SELECT
            id,
            company_name,
            drive_date,
            attendance_marked
        FROM companies
        ORDER BY drive_date DESC
    """)

    companies = cur.fetchall()

    conn.close()

    return render_template(
        "attendance.html",
        companies=companies
    )

@app.route("/mark_attendance/<int:company_id>", methods=["GET", "POST"])
def mark_attendance(company_id):
    if "admin" not in session:
        return redirect("/login")

    with get_db_connection() as conn, conn.cursor(pymysql.cursors.DictCursor) as cur:
        if request.method == "POST" and not valid_admin_csrf():
            flash("The request expired. Refresh the page and try again.", "warning")
            return redirect(url_for("mark_attendance", company_id=company_id))

        query = "SELECT * FROM companies WHERE id=%s"
        cur.execute(query + (" FOR UPDATE" if request.method == "POST" else ""), (company_id,))
        company = cur.fetchone()
        if not company:
            flash("Placement drive not found.", "warning")
            return redirect("/attendance")
        if company["attendance_marked"]:
            return redirect(url_for("view_attendance", company_id=company_id))

        cur.execute("SELECT id, usn, name, branch FROM students ORDER BY usn")
        students = cur.fetchall()

        if request.method == "POST":
            if not students:
                flash("Add students before recording attendance.", "warning")
                return redirect("/students")
            records = [(student["id"], request.form.get(str(student["id"])) or
                        request.form.get(f"attendance_{student['id']}")) for student in students]
            if any(status not in {"Attended", "Missed"} for _, status in records):
                flash("Mark each student Attended or Missed before saving.", "warning")
                return render_template("mark_attendance.html", company=company, students=students,
                                       csrf_token=admin_csrf_token()), 400

            cur.execute("SELECT student_id FROM attendance WHERE company_id=%s", (company_id,))
            existing = {row["student_id"] for row in cur.fetchall()}
            new_records = [(student_id, company_id, status) for student_id, status in records
                           if student_id not in existing]
            if new_records:
                cur.executemany("INSERT INTO attendance (student_id, company_id, status) VALUES (%s,%s,%s)",
                                new_records)
            refresh_student_attendance_totals(cur, preserve_restrictions=True)
            cur.execute("UPDATE companies SET attendance_marked=1 WHERE id=%s", (company_id,))
            conn.commit()
            flash("Drive attendance saved.", "success")
            return redirect("/attendance")
    return render_template("mark_attendance.html", company=company, students=students,
                           csrf_token=admin_csrf_token())


@app.route("/view_attendance/<int:company_id>")
def view_attendance(company_id):

    if "admin" not in session:
        return redirect("/login")

    conn = get_db_connection()
    cur = conn.cursor(pymysql.cursors.DictCursor)

    # Company Details
    cur.execute("""
        SELECT *
        FROM companies
        WHERE id=%s
    """, (company_id,))

    company = cur.fetchone()

    # Attendance Details
    cur.execute("""
        SELECT
            students.usn,
            students.name,
            students.branch,
            attendance.status
        FROM attendance

        JOIN students
        ON attendance.student_id = students.id

        WHERE attendance.company_id=%s

        ORDER BY students.usn
    """, (company_id,))

    attendance = cur.fetchall()

    conn.close()

    return render_template(
        "view_attendance.html",
        company=company,
        attendance=attendance
    )

@app.post("/save_attendance/<int:company_id>")
def save_attendance(company_id):
    """Keep the old form endpoint pointed at the same validated write path."""
    return mark_attendance(company_id)


@app.route("/logout")
def logout():

    # Remove admin session
    session.pop("admin", None)
    session.pop("admin_csrf_token", None)

    flash("Admin logged out successfully.", "success")

    # Redirect to Home Page
    return redirect("/")


if __name__ == "__main__":
    debug_mode = os.getenv("FLASK_DEBUG", "false").lower() == "true"
    app.run(debug=debug_mode, port=int(os.getenv("PORT", "8000")))
