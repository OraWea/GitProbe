from __future__ import annotations

import argparse
from pathlib import Path

from .llm import LocalQwenClient
from .orchestrator import GitDoctorAgent


DEFAULT_REQUEST = "请对这个 Windows 环境下的 Git 仓库做一次体检，并排查可能的权限问题。"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="git-repo-doctor-agent",
        description="Windows Git 仓库体检与权限排障 Agent",
    )
    parser.add_argument(
        "--repo",
        default=None,
        help="要检查的 Git 仓库路径；不提供时会先弹出文件夹选择框。",
    )
    parser.add_argument(
        "--question",
        default=DEFAULT_REQUEST,
        help="给 Agent 的自然语言任务描述。",
    )
    parser.add_argument(
        "--include-fsck",
        action="store_true",
        help="额外运行 git fsck --no-progress 检查对象库。",
    )
    parser.add_argument(
        "--use-llm",
        action="store_true",
        help="启用本地 Qwen 模型进行工具规划和结果汇总；未启用时使用确定性调度，便于快速验收。",
    )
    parser.add_argument(
        "--model-path",
        default="Qwen2-VL-2B-Instruct",
        help="本地 Qwen 模型目录，默认使用项目中的 Qwen2-VL-2B-Instruct。",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="输出完整 JSON 报告。",
    )
    return parser


def choose_repo_path() -> Path | None:
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        selected = filedialog.askdirectory(title="请选择要体检的 Git 仓库文件夹")
        root.destroy()
        if selected:
            return Path(selected).expanduser().resolve()
    except Exception:
        pass

    typed = input("请输入要体检的 Git 仓库路径，直接回车取消: ").strip().strip('"')
    if not typed:
        return None
    return Path(typed).expanduser().resolve()


def main() -> int:
    args = build_parser().parse_args()
    repo_path = Path(args.repo).expanduser().resolve() if args.repo else choose_repo_path()
    if repo_path is None:
        print("已取消：未选择 Git 仓库路径。")
        return 2

    llm = LocalQwenClient(Path(args.model_path)) if args.use_llm else None
    agent = GitDoctorAgent(llm=llm, include_fsck=args.include_fsck)
    report = agent.run(user_request=args.question, repo_path=repo_path)

    if args.json:
        print(report.model_dump_json(indent=2))
    else:
        print(report.answer)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
