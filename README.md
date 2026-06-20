# Windows Git 仓库体检与权限排障 Agent

这是一个为作业要求定制的单一用途 AI Agent：面向 Windows 环境，检查本地 Git 仓库健康状态，并排查常见权限问题。项目使用标准 LLM Function Calling 形态把 Agent 的“大脑”和本地工具连接起来；需要模型推理时，默认调用项目目录中的 `Qwen2-VL-2B-Instruct` 本地模型。

## 架构对应作业要求

1. 工具调用 / Skills

- `inspect_git_repository`：调用本机 `git.exe`，检查 worktree、分支、状态、remote、`user.name`、`user.email`、`core.autocrlf`、`core.filemode`，可选运行 `git fsck`。
- `inspect_windows_permissions`：检查 Windows 文件系统读写权限、写入探针、ACL owner、`.git` 元数据目录可读写性、残留 `index.lock`。

2. 上下文集成

- 使用 OpenAI 兼容的 Function Calling 工具 schema：`{"type":"function","function":{"name","description","parameters"}}`。
- 函数参数由 Pydantic 模型生成 JSON Schema，再由调度循环校验和执行。
- 工具读取的是本机真实上下文：Git 命令输出、Windows 路径、ACL、临时写入探针结果。

3. Vibe Coding 说明

- 样板代码由 AI 辅助生成：Pydantic 参数模型、function schema 导出、子进程封装、Qwen 本地模型包装、CLI 参数解析。
- 人主要关注 Agent 的 system prompt、工具边界和 orchestration loop。

## 运行方式

启动后先选择文件夹，不加载大模型：

```powershell
python -m git_repo_doctor_agent
```

也可以直接指定路径，适合命令行验收：

```powershell
python -m git_repo_doctor_agent --repo .
```

输出完整 JSON，便于截图或写报告：

```powershell
python -m git_repo_doctor_agent --repo . --json
```

启用本地 Qwen 进行工具规划和中文汇总：

```powershell
python -m git_repo_doctor_agent --repo . --use-llm --model-path .\Qwen2-VL-2B-Instruct
```

大型仓库需要对象库检查时：

```powershell
python -m git_repo_doctor_agent --repo C:\path\to\repo --include-fsck
```

## 核心文件

- `git_repo_doctor_agent/models.py`：Pydantic 参数模型和报告模型。
- `git_repo_doctor_agent/tools.py`：两个独立工具技能和 function-calling schema。
- `git_repo_doctor_agent/llm.py`：本地 Qwen2-VL 模型调用封装。
- `git_repo_doctor_agent/prompts.py`：系统提示词、工具规划提示词、报告汇总提示词和排障清单。
- `git_repo_doctor_agent/orchestrator.py`：system prompt、工具规划、参数校验、工具执行、结果汇总。
- `git_repo_doctor_agent/cli.py`：命令行入口。

## 提示词工程设计

`prompts.py` 将提示词拆成三层，便于展示工程量和调试边界：

- `SYSTEM_PROMPT`：定义 Agent 身份、专业边界、工具使用原则、诊断顺序、安全约束和输出风格。
- `PLANNING_GUIDE`：专门约束 function calling 规划，要求模型根据用户请求选择工具，并严格输出可校验 JSON。
- `SUMMARY_GUIDE`：专门约束报告生成，要求模型按阻断项、风险项、可维护性项组织结论。

提示词中内置了 Windows Git 排障检查表，包括路径真实性、Git worktree、`git.exe`、分支状态、工作区状态、remote、提交身份、换行配置、filemode、`.git` 权限、`index.lock`、ACL owner 和写入探针。这样模型不会只凭通用知识回答，而是围绕工具返回的真实上下文做诊断。

## 设计要点

- 默认模式使用确定性调度，会同时调用两个必选技能，适合课堂演示和低配置电脑验收。
- `--use-llm` 模式会加载本地 Qwen 模型，由模型先输出 function-calling JSON 计划，再执行工具。
- 如果本地模型加载失败或输出 JSON 不合法，Agent 会记录警告并回退到确定性工具计划，保证排障功能仍可运行。
