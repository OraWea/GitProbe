from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel

from .models import GitRepoHealthArgs, ToolResult, WindowsPermissionProbeArgs


RUN_TIMEOUT_SECONDS = 12


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable[[BaseModel], ToolResult]

    def function_schema(self) -> dict[str, Any]:
        """Return an OpenAI-compatible function-calling tool schema."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.args_model.model_json_schema(),
            },
        }


def _run(args: list[str], cwd: Path | None = None, timeout: int = RUN_TIMEOUT_SECONDS) -> dict[str, Any]:
    executable = shutil.which(args[0])
    if executable is None:
        return {
            "ok": False,
            "returncode": None,
            "stdout": "",
            "stderr": f"Executable not found on PATH: {args[0]}",
            "command": args,
        }

    try:
        completed = subprocess.run(
            [executable, *args[1:]],
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return {
            "ok": False,
            "returncode": None,
            "stdout": exc.stdout or "",
            "stderr": f"Command timed out after {timeout}s.",
            "command": args,
        }

    return {
        "ok": completed.returncode == 0,
        "returncode": completed.returncode,
        "stdout": completed.stdout.strip(),
        "stderr": completed.stderr.strip(),
        "command": args,
    }


def _split_lines(value: str) -> list[str]:
    return [line.strip() for line in value.splitlines() if line.strip()]


def _resolve_path(path_text: str) -> Path:
    return Path(path_text).expanduser().resolve()


def _git_dir_from_worktree(repo_path: Path) -> Path | None:
    dot_git = repo_path / ".git"
    if dot_git.is_dir():
        return dot_git
    if not dot_git.is_file():
        return None

    try:
        content = dot_git.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return dot_git

    prefix = "gitdir:"
    if not content.lower().startswith(prefix):
        return dot_git

    pointer = content[len(prefix) :].strip()
    git_dir = Path(pointer)
    if not git_dir.is_absolute():
        git_dir = (repo_path / git_dir).resolve()
    return git_dir


def inspect_git_repository(raw_args: BaseModel) -> ToolResult:
    args = GitRepoHealthArgs.model_validate(raw_args)
    repo_path = _resolve_path(args.repo_path)
    findings: list[str] = []
    data: dict[str, Any] = {"repo_path": str(repo_path)}

    if not repo_path.exists():
        return ToolResult(
            tool="inspect_git_repository",
            status="error",
            summary="目标路径不存在。",
            findings=[f"找不到路径: {repo_path}"],
            data=data,
        )

    git_version = _run(["git", "--version"])
    data["git_version"] = git_version
    if not git_version["ok"]:
        return ToolResult(
            tool="inspect_git_repository",
            status="error",
            summary="系统 PATH 中找不到 git.exe，无法执行仓库体检。",
            findings=[git_version["stderr"]],
            data=data,
        )

    top_level_cmd = _run(["git", "-C", str(repo_path), "rev-parse", "--show-toplevel"])
    data["top_level"] = top_level_cmd
    if not top_level_cmd["ok"]:
        findings.append("该路径不是 Git 工作区，或当前用户无法读取 Git 元数据。")
        if top_level_cmd["stderr"]:
            findings.append(top_level_cmd["stderr"])
        return ToolResult(
            tool="inspect_git_repository",
            status="error",
            summary="未识别到可用 Git 仓库。",
            findings=findings,
            data=data,
        )

    worktree = _resolve_path(top_level_cmd["stdout"])
    data["worktree"] = str(worktree)

    status_cmd = _run(["git", "-C", str(worktree), "status", "--porcelain=v1", "-b"])
    remote_cmd = _run(["git", "-C", str(worktree), "remote", "-v"])
    branch_cmd = _run(["git", "-C", str(worktree), "branch", "--show-current"])
    autocrlf_cmd = _run(["git", "-C", str(worktree), "config", "--get", "core.autocrlf"])
    filemode_cmd = _run(["git", "-C", str(worktree), "config", "--get", "core.filemode"])
    username_cmd = _run(["git", "-C", str(worktree), "config", "--get", "user.name"])
    email_cmd = _run(["git", "-C", str(worktree), "config", "--get", "user.email"])

    data.update(
        {
            "status": status_cmd,
            "remotes": remote_cmd,
            "branch": branch_cmd,
            "core.autocrlf": autocrlf_cmd,
            "core.filemode": filemode_cmd,
            "user.name": username_cmd,
            "user.email": email_cmd,
        }
    )

    status_lines = _split_lines(status_cmd["stdout"])
    if status_cmd["ok"] and status_lines:
        branch_line = status_lines[0]
        changed = [line for line in status_lines[1:] if line]
        data["status_lines"] = status_lines
        if branch_line.startswith("##"):
            findings.append(f"当前分支状态: {branch_line[3:]}")
        if changed:
            findings.append(f"工作区存在 {len(changed)} 条未提交或未跟踪变更。")
    elif not status_cmd["ok"]:
        findings.append(f"`git status` 失败: {status_cmd['stderr']}")
    else:
        findings.append("工作区干净。")

    if not _split_lines(remote_cmd["stdout"]):
        findings.append("未配置远程仓库 remote，push/pull 相关问题需要先添加远程地址。")

    if not branch_cmd["stdout"]:
        findings.append("当前可能处于 detached HEAD 或未创建分支状态。")

    if not username_cmd["stdout"] or not email_cmd["stdout"]:
        findings.append("Git 提交身份未完整配置，需要设置 user.name 和 user.email。")

    if filemode_cmd["stdout"].lower() == "true":
        findings.append("core.filemode=true；Windows 上如出现无意义权限位变更，可考虑设为 false。")

    if autocrlf_cmd["stdout"].lower() not in {"true", "false", "input"}:
        findings.append("core.autocrlf 未显式配置；跨平台项目建议明确换行策略。")

    if args.include_fsck:
        fsck_cmd = _run(["git", "-C", str(worktree), "fsck", "--no-progress"], timeout=60)
        data["fsck"] = fsck_cmd
        if not fsck_cmd["ok"]:
            findings.append(f"`git fsck` 报告对象库问题: {fsck_cmd['stderr'] or fsck_cmd['stdout']}")
        else:
            findings.append("`git fsck` 未发现对象库错误。")

    warning_markers = ("失败", "问题", "未配置", "未完整", "detached", "无意义", "未显式")
    status = "warning" if any(any(marker in item for marker in warning_markers) for item in findings) else "ok"
    return ToolResult(
        tool="inspect_git_repository",
        status=status,
        summary="完成 Git 仓库体检。",
        findings=findings,
        data=data,
    )


def _run_write_probe(directory: Path) -> dict[str, Any]:
    if not directory.exists() or not directory.is_dir():
        return {"ok": False, "detail": "目标不是目录，无法创建写入探针文件。"}

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix=".git-doctor-",
            suffix=".tmp",
            dir=str(directory),
            delete=False,
        ) as handle:
            handle.write("write probe\n")
            probe_path = Path(handle.name)
        probe_path.unlink(missing_ok=True)
        return {"ok": True, "detail": f"可在 {directory} 创建并删除临时文件。"}
    except OSError as exc:
        return {"ok": False, "detail": f"写入探针失败: {exc}"}


def _read_acl(path: Path) -> dict[str, Any]:
    path_literal = str(path).replace("'", "''")
    script = """
$ErrorActionPreference = 'Stop'
$p = '__PATH_LITERAL__'
$acl = Get-Acl -LiteralPath $p
$entries = @($acl.Access | Select-Object IdentityReference, FileSystemRights, AccessControlType, IsInherited)
[PSCustomObject]@{
  Owner = $acl.Owner
  Access = $entries
} | ConvertTo-Json -Depth 5 -Compress
""".replace("__PATH_LITERAL__", path_literal)
    result = _run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script])
    if not result["ok"]:
        return {"ok": False, "error": result["stderr"] or result["stdout"]}
    try:
        payload = json.loads(result["stdout"])
    except json.JSONDecodeError:
        return {"ok": False, "error": "PowerShell ACL output was not valid JSON.", "raw": result["stdout"]}
    return {"ok": True, "acl": payload}


def inspect_windows_permissions(raw_args: BaseModel) -> ToolResult:
    args = WindowsPermissionProbeArgs.model_validate(raw_args)
    target_path = _resolve_path(args.target_path)
    findings: list[str] = []
    data: dict[str, Any] = {"target_path": str(target_path)}

    if not target_path.exists():
        return ToolResult(
            tool="inspect_windows_permissions",
            status="error",
            summary="目标路径不存在。",
            findings=[f"找不到路径: {target_path}"],
            data=data,
        )

    probe_base = target_path if target_path.is_dir() else target_path.parent
    access = {
        "read": os.access(target_path, os.R_OK),
        "write": os.access(probe_base, os.W_OK),
        "execute": os.access(target_path, os.X_OK),
    }
    data["os_access"] = access
    if access["read"]:
        findings.append("当前用户对目标路径有读取权限。")
    else:
        findings.append("当前用户对目标路径缺少读取权限。")

    write_probe = _run_write_probe(probe_base)
    data["write_probe"] = write_probe
    findings.append(write_probe["detail"])

    acl = _read_acl(target_path)
    data["acl"] = acl
    if acl["ok"]:
        owner = acl["acl"].get("Owner", "未知")
        findings.append(f"Windows ACL 所有者: {owner}")
    else:
        findings.append(f"无法读取 Windows ACL: {acl.get('error', '未知错误')}")

    if args.check_git_dir and target_path.is_dir():
        git_dir = _git_dir_from_worktree(target_path)
        data["git_dir"] = str(git_dir) if git_dir else None
        if git_dir is None:
            findings.append("未发现 .git 目录或 gitdir 指针。")
        elif not git_dir.exists():
            findings.append(f"Git 元数据路径不存在: {git_dir}")
        else:
            git_access = {
                "read": os.access(git_dir, os.R_OK),
                "write": os.access(git_dir, os.W_OK),
            }
            data["git_dir_access"] = git_access
            if git_access["read"] and git_access["write"]:
                findings.append(f"当前用户可读写 Git 元数据目录: {git_dir}")
            else:
                findings.append(f"当前用户无法完整读写 Git 元数据目录: {git_dir}")

            lock_file = git_dir / "index.lock"
            data["index_lock"] = str(lock_file)
            if lock_file.exists():
                findings.append(f"发现残留锁文件: {lock_file}")

    warning_markers = ("缺少", "失败", "无法", "不存在", "残留")
    status = "warning" if any(any(marker in item for marker in warning_markers) for item in findings) else "ok"
    return ToolResult(
        tool="inspect_windows_permissions",
        status=status,
        summary="完成 Windows 权限与 ACL 探测。",
        findings=findings,
        data=data,
    )


TOOLS: dict[str, ToolSpec] = {
    "inspect_git_repository": ToolSpec(
        name="inspect_git_repository",
        description=(
            "Inspect a local Git repository on Windows: git availability, worktree, branch, status, remotes, "
            "identity config, line-ending config, filemode config, and optional fsck."
        ),
        args_model=GitRepoHealthArgs,
        handler=inspect_git_repository,
    ),
    "inspect_windows_permissions": ToolSpec(
        name="inspect_windows_permissions",
        description=(
            "Inspect Windows filesystem permissions for a path: read/write probes, ACL owner, .git directory "
            "access, and stale Git lock files."
        ),
        args_model=WindowsPermissionProbeArgs,
        handler=inspect_windows_permissions,
    ),
}


def function_schemas() -> list[dict[str, Any]]:
    return [tool.function_schema() for tool in TOOLS.values()]
