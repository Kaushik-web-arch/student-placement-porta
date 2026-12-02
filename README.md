# Student Placement Portal

A local Flask and MySQL application for managing campus placement drives. Administrators import student records, manage drives and record attendance. Students sign in separately to see their own profiles, attendance history and eligibility status. Both views use the same database, so an administrator's profile edit appears in the student portal without a second import.

**Portfolio project by Kaushik Santhosh.** I built the database-backed administrator and student workflows, including bulk import, first-login password changes, and attendance reconciliation when a drive is deleted.

![Administrator profile screen with demo data](docs/screenshots/admin-student-profile.png)

## What to look at first

| Workflow | What the app does |
| --- | --- |
| Student onboarding | Imports `.csv`, `.xlsx` or `.xls` files with `USN`, `Name`, `Email` and `Branch` columns. Uses each student's USN as the initial username and generates a temporary password. |
| Shared student records | An admin edits a student's name, USN, email, branch or status. The student session resolves the same database record, even after a USN change. |
| Drive attendance | Admins create, reschedule and delete drives and record attendance. Students see their history and latest five drive results. Five missed drives trigger debarment; deleting a drive recalculates the totals. |
| Account lifecycle | Students replace temporary credentials at first login. Admins can reset or delete an account; deletion removes linked records and invalidates the deleted student's session on their next request to a protected page. |

**Stack:** Python 3.12, Flask, Jinja, Bootstrap 5, MySQL 8 via PyMySQL, and pandas for file imports. [Application routes](app.py) | [Database schema](database/schema.sql) | [Regression tests](tests/test_admin_student_controls.py).

## Run locally

1. Install **Python 3.12**, **MySQL Server 8** and Git, then clone the repository:

   ```bash
   git clone https://github.com/Kaushik-web-arch/student-placement-porta.git
   cd student-placement-porta
   ```

2. Run the entire [schema script](database/schema.sql) in MySQL Workbench, or run `mysql -u root -p < database/schema.sql` from a Bash shell. It creates the `placement_portal` database, tables and a demo administrator. Use a fresh local database, not a server containing student records.

3. Create an environment and copy the configuration template:

   **Windows PowerShell**
   ```powershell
   py -3.12 -m venv .venv
   Copy-Item .env.example .env
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

   **macOS / Linux**
   ```bash
   python3.12 -m venv .venv
   cp .env.example .env
   ./.venv/bin/python -m pip install -r requirements.txt
   ```

4. In `.env`, set `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD` and `DB_NAME` for the local database. Set `SECRET_KEY` to a random value, for example the output of `python -c "import secrets; print(secrets.token_hex(32))"`. Keep `.env` out of Git. Set `FLASK_DEBUG=false` if you do not need debug mode.

5. Start the server with `.\.venv\Scripts\python.exe app.py` (Windows) or `./.venv/bin/python app.py` (macOS/Linux). Open **http://127.0.0.1:8000**; if you set a different `PORT`, use that port instead.

## Try it with fictional data

1. Sign in at `/login` using the schema's **local-only** demo account (`admin` / `admin123`). Open the student import page and upload [the 30-student demo CSV](sample_data/students_30_demo.csv). Keep one generated temporary credential for the next step.
2. Open `/student_login` in a separate browser profile, sign in with that student's USN and temporary password, and choose a new password. Open **Student Profile**.
3. Back in the admin workspace, edit that student's name or USN. Refresh **Student Profile** to see the updated value.
4. Create a demo placement drive and mark attendance. Check the student's attendance history. Delete the demo drive and check that its attendance entry disappears and missed-drive totals have been recalculated.

## Verification and scope

From the project root, with the dependencies installed:

```bash
python -m unittest discover -s tests -v
```

Use your virtual environment's Python if it is not activated. At source revision [`9470312`](https://github.com/Kaushik-web-arch/student-placement-porta/commit/9470312), all 11 regression tests passed on Python 3.12.16 using Flask's test client and a fake database. A separate local server check confirmed that the home page and both sign-in pages loaded and that unauthenticated dashboard requests redirected to their respective sign-in pages. Both bundled demo CSV files parsed successfully. Those checks did not run the full workflow against a live MySQL server.

This is a local portfolio demo, not a production student information system. The current eligibility workflow is based on missed-drive status, not automated CGPA or skills matching. The application stores temporary credentials in readable form until replacement, accepts legacy plaintext passwords for compatibility, and validates CSRF tokens on selected administrative actions only. Do not expose the demo account publicly or import real student records.

See [LICENSE](LICENSE) for current terms and the treatment of earlier MIT-licensed material.
