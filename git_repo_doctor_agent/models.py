from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class GitRepoHealthArgs(BaseModel):
    """Arguments for the Git repository inspection skill."""

    repo_path: str = Field(
        ...,
        description="Windows path to the Git repository or a directory that may be inside it.",
    )
    include_fsck: bool = Field(
        default=False,
        description="Run `git fsck --no-progress` for object database checks. This can be slower on large repositories.",
    )


class WindowsPermissionProbeArgs(BaseModel):
    """Arguments for the Windows permission inspection skill."""

    target_path: str = Field(
        ...,
        description="Windows file or directory path whose filesystem permissions should be checked.",
    )
    check_git_dir: bool = Field(
        default=True,
        description="If target_path is a Git worktree, also inspect the .git directory or gitdir pointer.",
    )


class FunctionCall(BaseModel):
    name: str = Field(..., description="Name of the function/tool to call.")
    arguments: dict[str, Any] = Field(
        default_factory=dict,
        description="JSON object containing arguments for the selected function.",
    )


class FunctionCallingPlan(BaseModel):
    tool_calls: list[FunctionCall] = Field(
        default_factory=list,
        description="Ordered function calls needed to answer the user request.",
    )


class ToolResult(BaseModel):
    tool: str
    status: Literal["ok", "warning", "error"]
    summary: str
    findings: list[str] = Field(default_factory=list)
    data: dict[str, Any] = Field(default_factory=dict)


class AgentReport(BaseModel):
    user_request: str
    tool_results: list[ToolResult]
    answer: str
