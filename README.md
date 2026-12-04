# Placement Studio

A campus placement portal for two groups who need to see the same process from different sides. Students can tell **which drives they qualify for and where their applications stand**. The placement office can publish drive rules, manage the roster and record decisions and attendance in one workspace.

**Build:** Flask and Jinja · MySQL 8 · Python · CSV/Excel roster import

**Portfolio maintainer:** Kaushik Santhosh

## What to try

![Placement Studio administrator queue, populated with fictional data](docs/screenshots/placement-admin.webp)

[See the student experience on mobile](docs/screenshots/placement-student.webp).

| Workspace | Walkthrough |
| --- | --- |
| Placement office | Import the fictional CSV roster, then add a drive with a role, deadline, accepted branches and minimum CGPA. The dashboard shows upcoming drives and counts by application status. |
| Student | Sign in with the generated temporary password and change it. Open **Opportunities** to see fit explanations, apply to an eligible drive, and follow its status. |
| Placement office | Open **Applications** to filter the queue and change a decision. The student's next page load shows that decision. Record attendance separately after the drive. |

### Interview feedback

From **Applications**, review an application, then open **Add feedback**. The placement office records the recruiter's 1–5 ratings, strengths, and what to practice next. Save an incomplete scorecard as a private draft, or publish a complete scorecard to that student. The student opens **View interview feedback** from the relevant drive in **Opportunities**. A published scorecard can be updated or withdrawn; this does not update the application decision or send an email. Recruiters do not need separate accounts.

A drive can accept every branch and use no CGPA threshold. If a drive requires a CGPA and a student does not have one on file, the portal explains what needs updating instead of silently rejecting the student. Applications close after the deadline, or once attendance is marked. If no deadline is entered, the drive date is used. The server rechecks eligibility on submission, and MySQL enforces one application per student per drive.

## Run a local demo

Use Python 3.12 and a local MySQL 8 server. From the repository root:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
mysql --protocol=TCP -u root -p -e "source database/schema.sql"
python app.py
```

On Windows PowerShell, activate with `.\.venv\Scripts\Activate.ps1` and use `Copy-Item .env.example .env`. Before starting the app, set the MySQL credentials in `.env` and replace the example `SECRET_KEY` value. Open [http://127.0.0.1:8000](http://127.0.0.1:8000).

The schema seeds a **local-only** admin: `admin` / `admin123`. Do not use that account or the Flask development server for a public deployment. Use [the fictional sample roster](sample_data/students_30_demo.csv), or a CSV with columns `USN,Name,Email,Branch,CGPA`; `CGPA` is optional. Temporary passwords are shown to the placement office until students reset them. Use fictional details for any recorded or shared demo.

### Upgrading an existing database

Back up the existing database and point `.env` at it. Run `python migrate_placement.py` before starting the updated app. It adds any missing placement columns and the applications and interview feedback tables without replacing existing records. Run it before upgrading an existing Placement Studio database as well. No cloud deployment or online student data is included.

## Check the project

```bash
python -m unittest discover -s tests -v
```

To also verify the workflow with an isolated MySQL 8 server, set its connection settings and `PLACEMENT_TEST_MYSQL=1`, then run the same command. The integration tests require a local test account allowed to create and drop their own uniquely named test databases. They cover migration, sign-in, roster import, eligible and ineligible submissions, duplicate prevention, application status changes, repeat-safe attendance, scorecard validation, draft/publish/withdraw, and student-only visibility.

- [Application routes and database access](app.py)
- [Eligibility rules](placement_rules.py)
- [Database schema](database/schema.sql)
- [License notice](LICENSE)
