"""The student-facing interview scorecard, separate from application decisions."""

RATING_FIELDS = (
    ("technical_skills", "Technical skills"),
    ("problem_solving", "Problem solving"),
    ("communication", "Communication"),
)
TEXT_FIELDS = (("strengths", "Strengths"), ("next_steps", "What to practice next"))
FEEDBACK_LIMIT = 800


def parse_feedback(form, *, publish):
    values = {}
    for key, label in RATING_FIELDS:
        value = form.get(key, "").strip()
        if value and value not in {"1", "2", "3", "4", "5"}:
            raise ValueError(f"{label} must be rated from 1 to 5.")
        if publish and not value:
            raise ValueError(f"Select a rating for {label.lower()} before publishing.")
        values[key] = int(value) if value else None
    for key, label in TEXT_FIELDS:
        value = form.get(key, "").strip()
        if len(value) > FEEDBACK_LIMIT:
            raise ValueError(f"{label} must be at most {FEEDBACK_LIMIT} characters.")
        if publish and not value:
            raise ValueError(f"Add {label.lower()} before publishing.")
        values[key] = value
    return values
