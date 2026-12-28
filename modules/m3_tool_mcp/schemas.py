"""Strict Pydantic v2 schemas and unified ToolResult contract for Module 3 (T01)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

IssueStatus = Literal["open", "in_progress", "resolved", "closed"]
IssuePriority = Literal["low", "medium", "high", "critical"]

VALID_STATUSES: tuple[str, ...] = ("open", "in_progress", "resolved", "closed")
VALID_PRIORITIES: tuple[str, ...] = ("low", "medium", "high", "critical")


class SearchIssuesInput(BaseModel):
    """Input schema for searching and paginating VibeMedic issues."""

    model_config = ConfigDict(extra="forbid")

    query: str | None = Field(
        default=None,
        max_length=100,
        description="Optional substring matched against issue title or description.",
    )
    status: IssueStatus | None = Field(
        default=None,
        description="Optional issue status filter: open, in_progress, resolved, or closed.",
    )
    priority: IssuePriority | None = Field(
        default=None,
        description="Optional issue priority filter: low, medium, high, or critical.",
    )
    limit: int = Field(
        default=5,
        ge=1,
        le=20,
        description="Maximum number of issues returned per page (1 to 20).",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Zero-based offset for paginating through matching issues.",
    )


class GetIssueInput(BaseModel):
    """Input schema for fetching a single issue by readable key."""

    model_config = ConfigDict(extra="forbid")

    issue_key: str = Field(
        ...,
        pattern=r"^VM-\d{3,6}$",
        description="Readable issue identifier matching ^VM-\\d{3,6}$ (for example, 'VM-101').",
    )


class UpdateIssueStatusInput(BaseModel):
    """Input schema for updating an issue status with idempotency protection."""

    model_config = ConfigDict(extra="forbid")

    issue_key: str = Field(
        ...,
        pattern=r"^VM-\d{3,6}$",
        description="Readable issue identifier matching ^VM-\\d{3,6}$ (for example, 'VM-101').",
    )
    new_status: IssueStatus = Field(
        ...,
        description="Target workflow status: open, in_progress, resolved, or closed.",
    )
    idempotency_key: str = Field(
        ...,
        min_length=8,
        max_length=64,
        pattern=r"^[a-zA-Z0-9_-]+$",
        description="Unique client key (8-64 alphanumeric, '_' or '-') preventing duplicate status writes.",
    )
    reason: str | None = Field(
        default=None,
        max_length=200,
        description="Optional short explanation for why the issue status is changing.",
    )


class DeleteIssueInput(BaseModel):
    """Input schema for deleting an issue (requires idempotency key and reason)."""

    model_config = ConfigDict(extra="forbid")

    issue_key: str = Field(
        ...,
        pattern=r"^VM-\d{3,6}$",
        description="Readable issue identifier matching ^VM-\\d{3,6}$ (for example, 'VM-101').",
    )
    idempotency_key: str = Field(
        ...,
        min_length=8,
        max_length=64,
        pattern=r"^[a-zA-Z0-9_-]+$",
        description="Unique client key (8-64 alphanumeric, '_' or '-') preventing duplicate delete requests.",
    )
    reason: str = Field(
        ...,
        min_length=3,
        max_length=200,
        description="Required brief justification for deleting the issue (3-200 characters).",
    )


class ToolResult(BaseModel):
    """Unified tool execution envelope returned to callers and models."""

    model_config = ConfigDict(extra="forbid")

    is_error: bool = Field(
        ...,
        description="False when the tool succeeded; True when validation or execution failed.",
    )
    tool_name: str = Field(
        ...,
        description="Name of the tool that produced this result.",
    )
    data: dict[str, Any] | None = Field(
        default=None,
        description="Structured result payload when is_error is False.",
    )
    error_code: str | None = Field(
        default=None,
        description="Machine-readable error category when is_error is True.",
    )
    message: str | None = Field(
        default=None,
        description="Concise safe error description without raw stack traces or SQL internals.",
    )
    hint: str | None = Field(
        default=None,
        description="Actionable next step telling the caller how to fix the call.",
    )

    def to_payload(self) -> dict[str, Any]:
        """Serialize strictly to success or error contract shape."""
        if not self.is_error:
            return {
                "is_error": False,
                "tool_name": self.tool_name,
                "data": self.data if self.data is not None else {},
            }
        return {
            "is_error": True,
            "tool_name": self.tool_name,
            "error_code": self.error_code or "TOOL_ERROR",
            "message": self.message or "Tool execution failed.",
            "hint": self.hint or "Check the tool arguments and try again.",
        }
