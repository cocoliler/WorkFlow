"""记录本轮基线环境（P0-2）。用法：仓库根目录执行
    D:\\Python312\\python.exe -B -X utf8 evidence/local/2026-12-03_ef-baseline/make_environment.py
"""

from __future__ import annotations

import datetime
import hashlib
import importlib.metadata as md
import json
import platform
import subprocess
import sys
from pathlib import Path

EVIDENCE = Path(__file__).resolve().parent


def git(*args: str) -> str:
    result = subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8")
    return result.stdout.strip()


def version(name: str) -> str | None:
    try:
        return md.version(name)
    except md.PackageNotFoundError:
        return None


environment = {
    "recorded_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
    "scope": "EF baseline / P0",
    "repositories": {
        "wf-observability": {
            "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
            "head": git("rev-parse", "HEAD"),
            "head_short": git("rev-parse", "--short", "HEAD"),
            "origin_main": git("rev-parse", "origin/main"),
            "dirty": bool(git("status", "--porcelain")),
        },
        "muti-agent-discussion": {
            "commit": "b4d2b33",
            "note": "A 负责人仓库，本轮未克隆，仅记录接口核对基线",
        },
        "SE-lib": {
            "commit": "1ff5a3b",
            "note": "B 负责人仓库，本轮未克隆，仅记录接口核对基线",
        },
    },
    "target_project": {
        "target_id": "desktop-todo",
        "base_commit": hashlib.sha1(b"desktop-todo-base").hexdigest(),
        "note": "Mock 上游使用 sha1('desktop-todo-base') 作为伪造基线；D 的真实目标项目尚未交付",
    },
    "runtime": {
        "python": platform.python_version(),
        "python_executable": sys.executable,
        "platform": platform.platform(),
        "node": subprocess.run(["node", "-v"], capture_output=True, text=True).stdout.strip(),
        "pip": {"jsonschema": version("jsonschema"), "pyinstaller": version("pyinstaller")},
    },
    "model_adapter": {"coding": "none (MOCK only)", "provider": None},
    "test_command": "D:\\Python312\\python.exe -B -m unittest discover -s prototype/tests -t .",
}

(EVIDENCE / "environment.json").write_text(
    json.dumps(environment, ensure_ascii=False, indent=2), encoding="utf-8"
)
print(json.dumps(environment, ensure_ascii=False, indent=2))
