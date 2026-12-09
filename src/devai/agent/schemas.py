"""Strict contracts for everything a model is allowed to return.

The workflow never trusts free-form model text: an edit plan, an analysis answer,
the result of validating a plan and the outcome of a test run each have a Pydantic
schema.  These schemas are also sent to Ollama as ``format`` (JSON Schema), so the
decoder itself is constrained to produce a structurally valid object.  Structural
validity is necessary but not sufficient: paths, secrets, snippets and syntax are
still checked in :mod:`devai.agent.edits` before a single byte is written.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator

__all__ = [
    "AnalysisResult",
    "FileEdit",
    "ImplementationPlan",
    "TestResult",
    "ValidationResult",
    "schema_for",
]


class FileEdit(BaseModel):
    """One file change.  ``new`` is the replacement text (or the whole new file)."""

    model_config = ConfigDict(extra="ignore")

    path: str = Field(description="project-relative path, e.g. shop/models.py")
    action: Literal["replace", "write", "replace_lines"] = Field(
        default="replace",
        description=(
            "replace an exact snippet, replace_lines by line number, or write a whole file"
        ),
    )
    old: str = Field(default="", description="exact existing snippet, required for replace")
    start_line: int = Field(
        default=0,
        ge=0,
        validation_alias=AliasChoices("start_line", "start"),
        description="first line to replace (1-based, inclusive) for replace_lines",
    )
    end_line: int = Field(
        default=0,
        ge=0,
        validation_alias=AliasChoices("end_line", "end"),
        description="last line to replace (1-based, inclusive) for replace_lines",
    )
    new: str = Field(
        default="",
        validation_alias=AliasChoices("new", "content", "replacement"),
        description="replacement text, or the full content of a new file",
    )
    summary: str = Field(default="", description="one short sentence")

    @field_validator("path")
    @classmethod
    def _path_not_empty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("path must not be empty")
        return value

    @model_validator(mode="after")
    def _consistent_action(self) -> FileEdit:
        if self.action == "replace":
            if not self.old:
                raise ValueError("action 'replace' requires a non-empty `old` snippet")
            if self.old == self.new:
                raise ValueError("`old` and `new` are identical; the edit changes nothing")
        elif self.action == "replace_lines":
            if self.start_line < 1 or self.end_line < self.start_line:
                raise ValueError(
                    "action 'replace_lines' requires 1 <= start_line <= end_line"
                )
            if not self.new.strip():
                raise ValueError("action 'replace_lines' requires non-empty `new` content")
        elif not self.new.strip():
            raise ValueError("action 'write' requires non-empty `new` content")
        return self


class ImplementationPlan(BaseModel):
    """The model's proposed change set: small, explicit, reviewable."""

    model_config = ConfigDict(extra="ignore")

    summary: str = Field(default="", description="what changes and why")
    edits: list[FileEdit] = Field(min_length=1, max_length=6)
    assumptions: list[str] = Field(default_factory=list)
    tests_to_run: list[str] = Field(default_factory=list)


class AnalysisResult(BaseModel):
    """A read-only answer about the project, with the evidence it relies on."""

    model_config = ConfigDict(extra="ignore")

    answer: str = Field(min_length=1)
    files: list[str] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list)
    confidence: Literal["low", "medium", "high"] = "medium"

    @field_validator("answer")
    @classmethod
    def _answer_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("answer must not be blank")
        return value


class ValidationResult(BaseModel):
    """Outcome of validating a plan before execution; fed back to the model on retry."""

    model_config = ConfigDict(extra="ignore")

    ok: bool
    problems: list[str] = Field(default_factory=list)
    checked: list[str] = Field(default_factory=list)


class TestResult(BaseModel):
    """Outcome of one real test/check command (never a model claim)."""

    model_config = ConfigDict(extra="ignore")
    #: Keep pytest from trying to collect this model as a test class.
    __test__ = False

    command: str
    passed: bool
    failed: int = Field(default=0, ge=0)
    output: str = ""


def schema_for(model: type[BaseModel]) -> dict[str, Any]:
    """JSON Schema handed to Ollama's ``format`` for grammar-constrained decoding."""
    schema = model.model_json_schema()
    schema.pop("title", None)
    return schema
