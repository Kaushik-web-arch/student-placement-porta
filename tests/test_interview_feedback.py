import unittest

from interview_feedback import parse_feedback


class FeedbackValidationTests(unittest.TestCase):
    def test_partial_draft(self):
        values = parse_feedback({"communication": " 3 ", "strengths": " Clear explanation "}, publish=False)
        self.assertEqual(values["communication"], 3)
        self.assertEqual(values["strengths"], "Clear explanation")
        self.assertIsNone(values["technical_skills"])

    def test_invalid_ratings_and_long_text(self):
        for value in ("-1", "0", "6", "1.5", "4x"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "1 to 5"):
                parse_feedback({"communication": value}, publish=False)
        with self.assertRaisesRegex(ValueError, "at most 800"):
            parse_feedback({"next_steps": "a" * 801}, publish=False)

    def test_publishing_requires_ratings_and_meaningful_notes(self):
        all_ratings = {"communication": "1", "technical_skills": "5", "problem_solving": "3"}
        with self.assertRaisesRegex(ValueError, "rating"):
            parse_feedback({}, publish=True)
        with self.assertRaisesRegex(ValueError, "practice"):
            parse_feedback(dict(all_ratings, strengths="Good detail", next_steps=" "), publish=True)
        result = parse_feedback(dict(all_ratings, strengths="Good detail", next_steps="Explain edge cases"), publish=True)
        self.assertEqual(result["next_steps"], "Explain edge cases")
