"""Fixed grading examples independent of the course's answer generator."""

import unittest

from teaching import course


# Each row keeps the input order, a reference response and a boundary mistake.
# For L4 the learner must subtract three reserved units from each raw input.
CASES = (
    ("L1", False, [26, 19, 20], "大于 小于 等于", "大于 小于 大于"),
    ("L1", True, [20, 26, 19], "等于 大于 小于", "大于 大于 小于"),
    (
        "L2",
        False,
        [26, 19, 20],
        "26大于20所以走高；19小于20所以走低；20等于20所以走高",
        "26大于20所以走高；19小于20所以走低；20等于20所以走低",
    ),
    (
        "L2",
        True,
        [20, 26, 19],
        "20等于20所以走中；26大于20所以走高；19小于20所以走低",
        "20等于20所以走高；26大于20所以走高；19小于20所以走低",
    ),
    ("L3", False, [26, 19, 20], "高 低 高", "高 低 低"),
    ("L3", True, [20, 26, 19], "中 高 低", "高 高 低"),
    ("L4", False, [29, 22, 23], "高 低 高", "高 低 低"),
    ("L4", True, [23, 29, 22], "中 高 低", "高 高 低"),
)


class CourseExamples(unittest.TestCase):
    def test_levels_boundaries_and_assistance(self):
        for level, two, inputs, correct, mistake in CASES:
            q = {
                "inputs": inputs,
                "two": two,
                "threshold": 20,
                "rubric": course.rubric_for(level),
                "reserved": 3 if level == "L4" else 0,
            }
            for answer, help_level, status, demonstrated in (
                (correct, "independent", "passed", True),
                (mistake, "independent", "not_passed", False),
                ("", "independent", "insufficient_evidence", False),
                (correct, "revealed", "passed", False),
            ):
                with self.subTest(
                    level=level, interval=two, answer=answer, help=help_level
                ):
                    attempt = {"id": "fixture", "question": q, "assistance": help_level}
                    result = course.grade(attempt, answer, "")
                    self.assertEqual(
                        (
                            result["status"],
                            result["demonstrated"],
                            result["assistance"],
                        ),
                        (status, demonstrated, help_level),
                    )
