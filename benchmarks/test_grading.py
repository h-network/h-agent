# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Offline checks for literal, structured and review benchmark answers."""

import json
import unittest

from grading import grade


BUGS = {"findings": ["pick_list:14", "shipping:19", "carton_count:25"]}
CLEAN = {"findings": []}
COUNTS = ("true_positives", "false_positives", "missed", "functions_found")


class GradingTests(unittest.TestCase):
    def test_literal(self):
        self.assertTrue(grade(" \nOK\t", "OK")["correct"])
        for answer in ('"OK"', "ok", "OK.", "OK\nOK", "```\nOK\n```"):
            self.assertFalse(grade(answer, "OK")["correct"])

    def test_object(self):
        target = {"service": "relay.service", "exit_status": 1, "files": ["a", "b"]}
        answer = '  {"files":["b","a"], "exit_status":1,"service":"relay.service"}\n'
        self.assertEqual(grade(answer, target), {"correct": True, "reason": "match"})
        for change in ({"exit_status": True}, {"exit_status": 1.0}, {"exit_status": "1"},
                       {"service": "relay.service "}, {"other": 1}, {"files": ["a", "b", "b"]},
                       {"files": ["a", "a"]}, {"files": [{}]}, {"files": "a,b"}):
            with self.subTest(change=change):
                result = grade(json.dumps(target | change), target)
                self.assertIs(result["correct"], False)
                self.assertTrue(result["reason"])

    def check_review(self, expected, findings, correct, counts):
        result = grade(json.dumps({"findings": findings}), expected)
        self.assertIs(result["correct"], correct)
        self.assertTrue(result["reason"])
        self.assertEqual(tuple(result[key] for key in COUNTS), counts)

    def test_exact_and_clean(self):
        self.check_review(BUGS, BUGS["findings"][::-1], True, (3, 0, 0, 3))
        self.check_review(CLEAN, [], True, (0, 0, 0, 0))
        self.check_review(BUGS, [], False, (0, 0, 3, 0))
        self.check_review(CLEAN, ["shipping:19"], False, (0, 1, 0, 0))

    def test_wrong_lines_and_duplicates(self):
        self.check_review(BUGS, ["shipping:18", "shipping:20", "pick_list:14", "other:25"],
                          False, (1, 3, 2, 2))
        self.check_review(BUGS, BUGS["findings"] + ["shipping:19"], False, (3, 1, 0, 3))

    def test_invalid_reviews_never_count_as_clean(self):
        for answer in ("", "null", "[]", "{}", '{"findings":[],"findings":[]}',
                       '{"findings":[],"extra":1}', '{"findings":null}', '{"findings":[1]}',
                       '{"findings":["pick_list"]}', '{"findings":["a:0"]}',
                       '```json\n{"findings":[]}\n```', '{"findings":[]} trailing'):
            with self.subTest(answer=answer):
                result = grade(answer, CLEAN)
                self.assertIs(result["correct"], False)
                self.assertTrue(result["reason"])
                for key in COUNTS:
                    self.assertIsNone(result[key])
