"""Shared exception types.

Keeping one small hierarchy means the CLI can map every expected failure to a
clear message and a non-zero exit code without catching bare ``Exception``.
"""

from __future__ import annotations


class DevAIError(Exception):
    """Base class for every expected DevAI failure."""


class ConfigError(DevAIError):
    """Invalid or contradictory configuration."""


class SecurityError(DevAIError):
    """A path/command/secret check refused the operation."""


class ApprovalDenied(SecurityError):
    """The operation was valid but the user (or the policy) did not approve it."""


class ToolError(DevAIError):
    """A tool could not complete for a non-security reason."""


class InsufficientRamError(DevAIError):
    """There is not enough free RAM to run the requested model safely."""


class RetrievalError(DevAIError):
    """The RAG layer could not index or search."""
