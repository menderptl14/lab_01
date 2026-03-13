"""
Scoring Service
===============
Reads the pytest JSON report produced by pytest-json-report
and calculates the student's score.

Score formula:
  score = (passed_tests / total_tests) * 100

pytest-json-report output structure (relevant fields):
  {
    "summary": {
      "total": 10,
      "passed": 8,
      "failed": 2,
      "error": 0
    },
    "tests": [
      {"nodeid": "tests/test_auth.py::test_foo", "outcome": "passed"},
      ...
    ]
  }
"""

import logging
from typing import Optional

logger = logging.getLogger(__name__)


def calculate_score(test_report: dict) -> dict:
    """
    Parse the pytest JSON report and return scoring data.

    Args:
        test_report: Parsed JSON dict from pytest-json-report

    Returns:
        {
          "passed": int,
          "failed": int,
          "total": int,
          "score": float,   # 0.0 – 100.0
          "details": list,  # per-test outcomes
        }
    """
    summary = test_report.get("summary", {})

    # Extract counts from the summary section
    total = summary.get("total", 0)
    passed = summary.get("passed", 0)
    failed = summary.get("failed", 0)
    errors = summary.get("error", 0)

    # Build a per-test detail list for the dashboard
    tests = test_report.get("tests", [])
    details = []
    for t in tests:
        details.append({
            "name": _short_name(t.get("nodeid", "unknown")),
            "outcome": t.get("outcome", "unknown"),
            "duration": round(t.get("call", {}).get("duration", 0), 3),
        })

    # Guard against division by zero
    if total == 0:
        logger.warning("Test report has total=0, cannot calculate score")
        score = 0.0
    else:
        score = round((passed / total) * 100, 1)

    result = {
        "passed": passed,
        "failed": failed,
        "errors": errors,
        "total": total,
        "score": score,
        "details": details,
    }

    logger.info(
        "Score: %d/%d = %.1f%%  (failed=%d, errors=%d)",
        passed, total, score, failed, errors,
    )
    return result


def _short_name(nodeid: str) -> str:
    """
    Convert a pytest node ID to a human-readable test name.
    e.g. "tests/test_auth.py::test_login_valid" → "test_login_valid"
    """
    parts = nodeid.split("::")
    return parts[-1] if parts else nodeid
