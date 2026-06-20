from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .llm import LocalQwenClient, LocalQwenUnavailable
from .models import AgentReport, FunctionCall, FunctionCallingPlan, ToolResult
from .prompts import SYSTEM_PROMPT, build_planning_prompt, build_summary_prompt
from .tools import TOOLS


class GitDoctorAgent:
    def __init__(
        self,
        llm: LocalQwenClient | None = None,
        include_fsck: bool = False,
    ) -> None:
        self.llm = llm
        self.include_fsck = include_fsck
        self.model_warning: str | None = None

    def run(self, user_request: str, repo_path: Path) -> AgentReport:
        plan = self._plan(user_request=user_request, repo_path=repo_path)
        results = self._execute(plan)
        answer = self._summarize(user_request=user_request, results=results)
        return AgentReport(user_request=user_request, tool_results=results, answer=answer)

    def _default_plan(self, repo_path: Path) -> FunctionCallingPlan:
        return FunctionCallingPlan(
            tool_calls=[
                FunctionCall(
                    name="inspect_git_repository",
                    arguments={
                        "repo_path": str(repo_path),
                        "include_fsck": self.include_fsck,
                    },
                ),
                FunctionCall(
                    name="inspect_windows_permissions",
                    arguments={
                        "target_path": str(repo_path),
                        "check_git_dir": True,
                    },
                ),
            ]
        )

    def _plan(self, user_request: str, repo_path: Path) -> FunctionCallingPlan:
        if self.llm is None:
            return self._default_plan(repo_path)

        prompt = build_planning_prompt(
            user_request=user_request,
            repo_path=str(repo_path),
            include_fsck=self.include_fsck,
        )
        try:
            raw = self.llm.generate(SYSTEM_PROMPT, json.dumps(prompt, ensure_ascii=False, indent=2))
            payload = _extract_json_object(raw)
            plan = FunctionCallingPlan.model_validate(payload)
        except (LocalQwenUnavailable, ValidationError, ValueError, json.JSONDecodeError) as exc:
            self.model_warning = f"本地 Qwen 工具规划失败，已切换到确定性工具计划: {exc}"
            return self._default_plan(repo_path)

        if not plan.tool_calls:
            return self._default_plan(repo_path)
        return plan

    def _execute(self, plan: FunctionCallingPlan) -> list[ToolResult]:
        results: list[ToolResult] = []
        if self.model_warning:
            results.append(
                ToolResult(
                    tool="local_qwen_planner",
                    status="warning",
                    summary="本地 Qwen 规划未成功，使用默认排障工具序列。",
                    findings=[self.model_warning],
                    data={},
                )
            )

        for call in plan.tool_calls:
            spec = TOOLS.get(call.name)
            if spec is None:
                results.append(
                    ToolResult(
                        tool=call.name,
                        status="error",
                        summary="模型请求了未注册工具。",
                        findings=[f"Unknown tool: {call.name}"],
                        data={"arguments": call.arguments},
                    )
                )
                continue

            try:
                args = spec.args_model.model_validate(call.arguments)
                results.append(spec.handler(args))
            except ValidationError as exc:
                results.append(
                    ToolResult(
                        tool=call.name,
                        status="error",
                        summary="工具参数未通过 Pydantic 校验。",
                        findings=[str(exc)],
                        data={"arguments": call.arguments},
                    )
                )
            except Exception as exc:  # pragma: no cover - defensive boundary
                results.append(
                    ToolResult(
                        tool=call.name,
                        status="error",
                        summary="工具执行出现未预期错误。",
                        findings=[repr(exc)],
                        data={"arguments": call.arguments},
                    )
                )
        return results

    def _summarize(self, user_request: str, results: list[ToolResult]) -> str:
        if self.llm is not None:
            prompt = build_summary_prompt(user_request=user_request, results=results)
            try:
                return self.llm.generate(
                    SYSTEM_PROMPT,
                    json.dumps(prompt, ensure_ascii=False, indent=2),
                )
            except LocalQwenUnavailable as exc:
                self.model_warning = f"本地 Qwen 汇总失败，已使用规则汇总: {exc}"

        return _rule_based_summary(results, self.model_warning)


def _extract_json_object(text: str) -> dict[str, Any]:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.strip("`")
        if stripped.lower().startswith("json"):
            stripped = stripped[4:].strip()

    start = stripped.find("{")
    end = stripped.rfind("}")
    if start < 0 or end < start:
        raise ValueError(f"No JSON object found in model output: {text[:200]}")
    return json.loads(stripped[start : end + 1])


def _rule_based_summary(results: list[ToolResult], model_warning: str | None = None) -> str:
    errors = [result for result in results if result.status == "error"]
    warnings = [result for result in results if result.status == "warning"]

    if errors:
        verdict = "总体结论：存在阻断项，需要先处理错误。"
    elif warnings:
        verdict = "总体结论：仓库可检查，但存在需要关注的配置或权限风险。"
    else:
        verdict = "总体结论：未发现明显 Git 或 Windows 权限阻断项。"

    lines = [verdict]
    if model_warning:
        lines.append(f"模型提示：{model_warning}")

    lines.append("")
    lines.append("证据：")
    for result in results:
        lines.append(f"- {result.tool}: {result.summary} [{result.status}]")
        for finding in result.findings[:8]:
            lines.append(f"  - {finding}")

    lines.append("")
    lines.append("建议下一步：")
    if errors:
        lines.append("- 先处理标记为 error 的工具结果；常见原因是路径不是 Git 仓库、git.exe 不在 PATH、或当前用户无权读取目录。")
    if any("user.name" in item or "user.email" in item for result in results for item in result.findings):
        lines.append("- 配置提交身份：git config --global user.name \"你的名字\"；git config --global user.email \"你的邮箱\"。")
    if any("remote" in item for result in results for item in result.findings):
        lines.append("- 如需 push/pull，先确认远程地址：git remote -v；缺失时用 git remote add origin <url>。")
    if any("index.lock" in item for result in results for item in result.findings):
        lines.append("- 确认没有 Git 进程正在运行后，再处理残留的 .git/index.lock。")
    if any("权限" in item or "ACL" in item for result in results for item in result.findings):
        lines.append("- 若读写探针失败，检查目录所有者、继承权限、杀毒软件拦截和是否位于受控文件夹。")
    if not errors and not warnings:
        lines.append("- 可以继续执行常规 Git 操作；如问题只在 push/pull 出现，再补充远程认证诊断。")
    return "\n".join(lines)
