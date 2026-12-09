"""Strict model-output schemas: malformed plans must never reach the filesystem."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from devai.agent.schemas import (
    AnalysisResult,
    FileEdit,
    ImplementationPlan,
    TestResult,
    ValidationResult,
    schema_for,
)


def test_file_edit_replace_requires_an_old_snippet():
    with pytest.raises(ValidationError):
        FileEdit.model_validate({"path": "app.py", "new": "VALUE = 2"})


def test_file_edit_accepts_the_content_alias_for_new():
    edit = FileEdit.model_validate({"path": "app.py", "action": "write", "content": "X = 1\n"})
    assert edit.new == "X = 1\n"
    assert edit.action == "write"


def test_file_edit_rejects_empty_path_and_noop_edit():
    with pytest.raises(ValidationError):
        FileEdit.model_validate({"path": "   ", "action": "write", "new": "x"})
    with pytest.raises(ValidationError):
        FileEdit.model_validate({"path": "a.py", "old": "x", "new": "x"})


def test_file_edit_write_requires_content():
    with pytest.raises(ValidationError):
        FileEdit.model_validate({"path": "a.py", "action": "write", "new": "  "})


def test_implementation_plan_needs_at_least_one_edit():
    with pytest.raises(ValidationError):
        ImplementationPlan.model_validate({"summary": "nothing", "edits": []})


def test_implementation_plan_is_capped_at_six_edits():
    edits = [{"path": f"m{index}.py", "action": "write", "new": "X = 1\n"} for index in range(7)]
    with pytest.raises(ValidationError):
        ImplementationPlan.model_validate({"summary": "too many", "edits": edits})


def test_analysis_result_requires_an_answer_and_known_confidence():
    result = AnalysisResult.model_validate(
        {"answer": "apply_discount divides by 1000", "files": ["shop/services.py"]}
    )
    assert result.confidence == "medium"
    with pytest.raises(ValidationError):
        AnalysisResult.model_validate({"answer": ""})
    with pytest.raises(ValidationError):
        AnalysisResult.model_validate({"answer": "x", "confidence": "certain"})


def test_validation_and_test_results_carry_measured_fields():
    validation = ValidationResult(ok=False, problems=["app.py: `old` not found"])
    assert not validation.ok and validation.problems
    test = TestResult(command="pytest -q", passed=False, failed=2, output="2 failed")
    assert not test.passed and test.failed == 2
    with pytest.raises(ValidationError):
        TestResult(command="pytest", passed=True, failed=-1)


def test_schema_for_is_a_json_schema_without_title():
    schema = schema_for(ImplementationPlan)
    assert "properties" in schema and "edits" in schema["properties"]
    assert "title" not in schema


def test_file_edit_replace_lines_needs_a_valid_range():
    edit = FileEdit.model_validate(
        {
            "path": "app.py",
            "action": "replace_lines",
            "start_line": 2,
            "end_line": 3,
            "new": "x = 2",
        }
    )
    assert (edit.start_line, edit.end_line) == (2, 3)
    alias = FileEdit.model_validate(
        {"path": "a.py", "action": "replace_lines", "start": 1, "end": 1, "new": "y = 1"}
    )
    assert alias.start_line == 1

    for bad in (
        {"path": "a.py", "action": "replace_lines", "new": "x"},
        {"path": "a.py", "action": "replace_lines", "start_line": 4, "end_line": 2, "new": "x"},
        {"path": "a.py", "action": "replace_lines", "start_line": 1, "end_line": 1, "new": " "},
    ):
        with pytest.raises(ValidationError):
            FileEdit.model_validate(bad)
