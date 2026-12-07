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
    def test_case_gate_rejects_bad_inputs_outputs_and_prompt(self):
        from teaching.learning import choose_lesson
        from unittest.mock import patch
        from copy import deepcopy

        task = {
            "id": "t",
            "key": "branch-1",
            "minutes": 20,
            "depends_on": ["t0"],
            "rubric": course.rubric_for("L4"),
        }
        q = course.problem(task, practice=True)
        n = q["threshold"] + q["reserved"]
        for mutation in (
            {"inputs": [n + 2, n + 3, n + 4]},
            {"inputs": [n - 1, n, n + 6, n + 6]},
            {"example": ["低", "低", "低"]},
            {"prompt": q["prompt"] + " 答案是低中高。"},
        ):
            with self.subTest(mutation=mutation):

                def bad_candidate(task, practice):
                    return dict(deepcopy(q), **mutation)

                with patch(
                    "teaching.learning.lesson",
                    side_effect=lambda task: course.lesson(task, bad_candidate),
                ):
                    material, node = choose_lesson(task)
                self.assertEqual(node, "case_failed")
                self.assertEqual(len(material["quality"]["previous_failures"]), 3)
        candidates = iter([{}, q])
        material = course.lesson(task, lambda task, practice: next(candidates))
        self.assertEqual(material["quality"]["attempts"], 2)
        self.assertEqual(material["quality"]["prerequisites"], ["t0"])
        self.assertEqual(
            material["quality"]["rubric_revision"], task["rubric"]["revision"]
        )

    def test_required_anchor_and_conflicting_evidence(self):
        from copy import deepcopy

        q = {
            "inputs": [19, 20, 26],
            "two": True,
            "threshold": 20,
            "rubric": course.rubric_for("L3"),
        }
        a = {"id": "sample", "question": q, "assistance": "independent"}
        rows = course.grade(a, "低 中 高", "")["criteria"]
        for changes, status in (
            ({"score": 75}, "not_passed"),
            ({"score": True}, "insufficient_evidence"),
            ({"missing": True}, "insufficient_evidence"),
            ({"uncertainty": 1}, "insufficient_evidence"),
            ({"input": 19}, "insufficient_evidence"),
            ({"evidence_type": "self_report"}, "insufficient_evidence"),
        ):
            with self.subTest(changes=changes):
                evidence = deepcopy(rows)
                evidence[1].update(changes)
                result = course.evaluate(a, evidence, True, "")
                self.assertEqual(
                    (result["status"], result["demonstrated"]), (status, False)
                )
        # Previously frozen revisions keep their original required-item cutoff.
        q["rubric"] = course.RUBRIC
        rows[1]["score"] = 75
        self.assertEqual(course.evaluate(a, rows, True, "")["status"], "passed")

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
