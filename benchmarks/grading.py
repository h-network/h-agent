# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Exact offline benchmark grading with location-level review diagnostics."""

from collections import Counter
import json
import re


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


def _review(found, expected):
    # Extra occurrences count as false positives. Function credit is distinct
    # so guessing several lines of one function cannot inflate the count.
    hits = sum((Counter(found) & Counter(expected)).values())
    names = {item.split(":")[0] for item in found}
    targets = {item.split(":")[0] for item in expected}
    return dict(true_positives=hits, false_positives=len(found) - hits,
                missed=len(expected) - hits, functions_found=len(names & targets))


def grade(answer, expected):
    """Compare a literal or flat JSON object, ignoring only outer space and list order."""
    answer = answer.strip()
    if isinstance(expected, str):
        correct = answer == expected
        return dict(correct=correct, reason="match" if correct else "literal mismatch")

    review = expected.keys() == {"findings"}
    result = {"correct": False}
    if review:
        result.update(true_positives=None, false_positives=None, missed=None, functions_found=None)
    try:
        actual = json.loads(answer, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        return dict(result, reason="invalid JSON or duplicate key")
    if not isinstance(actual, dict) or actual.keys() != expected.keys():
        return dict(result, reason="expected exact object keys")

    for key, target in expected.items():
        value = actual[key]
        if type(value) is not type(target):
            return dict(result, reason=f"wrong type for {key}")
        if isinstance(target, list):
            if not all(isinstance(item, str) for item in value):
                return dict(result, reason=f"expected strings in {key}")
            if review:
                if not all(re.fullmatch(r"[a-zA-Z_]\w*:[1-9][0-9]*", item) for item in value):
                    return dict(result, reason="invalid finding location")
                result.update(_review(value, target))
            if Counter(value) != Counter(target):
                return dict(result, reason=f"wrong items in {key}")
        elif value != target:
            return dict(result, reason=f"wrong value for {key}")
    return dict(result, correct=True, reason="match")
