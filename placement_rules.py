"""Placement policy shared by the opportunity list and application submission."""

from datetime import date
from decimal import Decimal, InvalidOperation


APPLICATION_STATUSES = ("Applied", "Shortlisted", "Offered", "Not selected")


def parse_cgpa(value, *, default=None):
    """Validate a CGPA on the institution's ten-point scale."""
    if value is None or not str(value).strip():
        return default
    try:
        score = Decimal(str(value).strip())
        if not score.is_finite() or not 0 <= score <= 10 or score != score.quantize(Decimal("0.01")):
            raise ValueError
    except (InvalidOperation, ValueError):
        raise ValueError("CGPA must be between 0 and 10 with at most two decimal places.") from None
    return score


def drive_details(form):
    """Parse the shared create/edit form, including optional eligibility rules."""
    name = form.get("company_name", "").strip()
    role = form.get("role_title", "").strip()
    description = form.get("description", "").strip()
    branches = ", ".join(dict.fromkeys(
        branch.strip().upper() for branch in form.get("eligible_branches", "").split(",")
        if branch.strip()
    ))
    if not name or len(name) > 100 or len(role) > 120 or len(branches) > 255 or len(description) > 3000:
        raise ValueError("Enter a company name and keep the description within 3,000 characters.")
    try:
        drive_date = date.fromisoformat(form.get("drive_date", ""))
        raw_deadline = form.get("application_deadline", "").strip()
        deadline = date.fromisoformat(raw_deadline) if raw_deadline else None
    except ValueError:
        raise ValueError("Enter valid dates for the drive and deadline.") from None
    if deadline and deadline > drive_date:
        raise ValueError("The application deadline cannot be after the drive date.")
    return name, drive_date, role or None, description or None, branches or None, parse_cgpa(form.get("min_cgpa"), default=0), deadline


def evaluate_fit(student, drive, today):
    deadline = drive.get("application_deadline") or drive.get("drive_date")
    if not deadline:
        return {"status": "Closed", "reasons": ["The placement office has not set a date yet."], "can_apply": False}
    if today > deadline or drive.get("attendance_marked"):
        return {"status": "Closed", "reasons": ["Applications are closed for this drive."], "can_apply": False}

    blockers, missing, checks = [], [], []
    if student.get("debarred"):
        blockers.append("Your placement account is currently restricted. Contact the placement office.")
    if student.get("first_login"):
        missing.append("Set your private password before applying.")

    branch = (student.get("branch") or "").strip().casefold()
    allowed = {item.strip().casefold() for item in (drive.get("eligible_branches") or "").split(",") if item.strip()}
    if allowed and not branch:
        missing.append("Ask the placement office to add your branch.")
    elif allowed and branch not in allowed:
        blockers.append(f"Accepted branches: {drive['eligible_branches']}.")
    elif allowed:
        checks.append("Your branch is eligible.")
    else:
        checks.append("Open to all branches.")

    minimum = drive.get("min_cgpa") or 0
    score = student.get("cgpa")
    if minimum and score is None:
        missing.append(f"Ask the placement office to add your CGPA. Minimum: {minimum:g}.")
    elif minimum and float(score) < float(minimum):
        blockers.append(f"Your CGPA is below the required {minimum:g}.")
    elif minimum:
        checks.append(f"You meet the {minimum:g} minimum CGPA.")
    else:
        checks.append("No minimum CGPA.")

    status = "Not eligible" if blockers else "Needs profile" if missing else "Eligible"
    return {"status": status, "reasons": blockers + missing + checks, "can_apply": status == "Eligible"}
