import unittest
from datetime import date, timedelta
from decimal import Decimal

from placement_rules import drive_details, evaluate_fit, parse_cgpa


class PlacementRulesTests(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 12, 1)
        self.student = {"branch": "cse", "cgpa": Decimal("8.10")}
        self.drive = {
            "drive_date": self.today + timedelta(days=5),
            "application_deadline": self.today + timedelta(days=1),
            "eligible_branches": " CSE, ECE ",
            "min_cgpa": 8.0,
        }

    def test_inclusive_deadline_and_cgpa(self):
        self.student["cgpa"] = 8
        result = evaluate_fit(self.student, self.drive, self.drive["application_deadline"])
        self.assertEqual(result["status"], "Eligible")
        self.assertTrue(result["can_apply"])

    def test_branch_and_cgpa_reasons_are_visible(self):
        self.student.update(branch="Civil", cgpa=7.5)
        result = evaluate_fit(self.student, self.drive, self.today)
        self.assertEqual(result["status"], "Not eligible")
        self.assertEqual(len(result["reasons"]), 2)

    def test_missing_cgpa_or_reset_requires_profile(self):
        self.student.update(cgpa=None, first_login=True)
        result = evaluate_fit(self.student, self.drive, self.today)
        self.assertEqual(result["status"], "Needs profile")
        self.assertFalse(result["can_apply"])

    def test_restricted_accounts_cannot_apply(self):
        result = evaluate_fit(dict(self.student, debarred=True), self.drive, self.today)
        self.assertFalse(result["can_apply"])
        self.assertIn("restricted", result["reasons"][0])

    def test_deadline_passed_or_attendance_closed(self):
        self.assertEqual(evaluate_fit(self.student, self.drive, self.drive["drive_date"])["status"], "Closed")
        self.assertEqual(evaluate_fit(self.student, dict(self.drive, attendance_marked=True), self.today)["status"], "Closed")

    def test_open_drive_without_restrictions(self):
        drive = {"drive_date": self.today}
        self.assertTrue(evaluate_fit({}, drive, self.today)["can_apply"])

    def test_numeric_and_form_validation(self):
        for value in ("-0.1", "11", "NaN", "Infinity", "8.123"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_cgpa(value)
        self.assertEqual(parse_cgpa("8.10"), Decimal("8.10"))
        self.assertIsNone(parse_cgpa(""))
        self.assertEqual(drive_details({"company_name": " Acme ", "drive_date": "2026-12-05",
                                        "eligible_branches": "CSE, ECE, cse"})[4], "CSE, ECE")
        with self.assertRaisesRegex(ValueError, "cannot be after"):
            drive_details({"company_name": "Acme", "drive_date": "2026-12-05", "application_deadline": "2026-12-06"})
