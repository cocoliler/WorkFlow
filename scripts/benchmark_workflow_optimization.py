"""Run and render the opt-in full snake workflow optimization benchmark."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
TEST = (
    "tests/test_workflow_optimization_benchmark.py"
    "::test_full_snake_replay_with_and_without_reuse"
)


def _run_sample(index, output, directory):
    sample_path = directory / f"s{index + 1}.json"
    environment = os.environ.copy()
    environment["FLOWSTUDIO_RUN_WORKFLOW_BENCHMARK"] = "1"
    environment["FLOWSTUDIO_WORKFLOW_BENCHMARK_OUTPUT"] = str(sample_path)
    command = [
        sys.executable, "-m", "pytest", "-q",
        "--basetemp", str(directory), TEST,
    ]
    completed = subprocess.run(
        command,
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"benchmark sample {index + 1} failed\n"
            f"{completed.stdout}\n{completed.stderr}"
        )
    return json.loads(sample_path.read_text(encoding="utf-8"))


def _median_sample(samples):
    ordered = sorted(
        samples,
        key=lambda sample: sample["optimized"]["wall_seconds"],
    )
    return ordered[(len(ordered) - 1) // 2]


def _range(samples, getter):
    values = [getter(sample) for sample in samples]
    return min(values), statistics.median(values), max(values)


def _seconds(value):
    return f"{value:.3f} 秒"


def _report(bundle):
    samples = bundle["samples"]
    sample = _median_sample(samples)
    baseline = sample["baseline"]
    optimized = sample["optimized"]
    baseline_resources = baseline["resources"]
    optimized_resources = optimized["resources"]
    baseline_reuse = baseline["reuse"]
    optimized_reuse = optimized["reuse"]
    optimized_delivery = optimized["delivery"]
    baseline_release = baseline["delivery"]
    wall_min, wall_median, wall_max = _range(
        samples, lambda row: row["optimized"]["wall_seconds"],
    )
    baseline_wall_min, baseline_wall_median, baseline_wall_max = _range(
        samples, lambda row: row["baseline"]["wall_seconds"],
    )

    rows = [
        ("总墙钟时间", _seconds(baseline["wall_seconds"]), _seconds(optimized["wall_seconds"]),
         "主线程观察值；见下方计时说明"),
        ("签收规格 / 冻结计划 / 执行 Run", "1 / 1 / 2", "1 / 1 / 2", "两组配置相同"),
        ("第二次 Run 复用节点", str(baseline_reuse["second_run_reused_nodes"]),
         str(optimized_reuse["second_run_reused_nodes"]), "文档变更对照中固定为 4 个代码节点"),
        ("第二次 Run 重跑节点", str(baseline_reuse["second_run_rerun_nodes"]),
         str(optimized_reuse["second_run_rerun_nodes"]), "只重跑 T5 文档节点"),
        ("模型调用", str(baseline_resources["model_calls"]),
         str(optimized_resources["model_calls"]),
         f"减少 {baseline_resources['model_calls'] - optimized_resources['model_calls']} 次"),
        ("工具调用", str(baseline_resources["tool_calls"]),
         str(optimized_resources["tool_calls"]),
         f"减少 {baseline_resources['tool_calls'] - optimized_resources['tool_calls']} 次"),
        ("脚本提供方记账 Token", str(baseline_resources["tokens"]),
         str(optimized_resources["tokens"]), "不是在线模型计费"),
        ("Node 校验启动", str(baseline_resources["node_check_launches"]),
         str(optimized_resources["node_check_launches"]),
         f"减少 {baseline_resources['node_check_launches'] - optimized_resources['node_check_launches']} 次"),
        ("Canonical runner 启动", str(baseline_resources["canonical_runner_launches"]),
         str(optimized_resources["canonical_runner_launches"]), "每次包含完整宿主向量"),
        ("浏览器进程启动", str(baseline_resources["browser_sessions"]),
         str(optimized_resources["browser_sessions"]),
         "含 Chrome/Edge 冷启动重试；固定 gate 调用数为 "
         f"{baseline_resources['browser_gates']} / {optimized_resources['browser_gates']}"),
        ("验证缓存命中 / 未命中",
         f"{baseline_reuse['verification_cache']['hits']} / {baseline_reuse['verification_cache']['misses']}",
         f"{optimized_reuse['verification_cache']['hits']} / {optimized_reuse['verification_cache']['misses']}",
         "冷复验始终真实执行，不计入缓存命中"),
        ("检查点恢复", str(baseline_reuse["checkpoint_restores"]),
         str(optimized_reuse["checkpoint_restores"]),
         "本基准不注入失败；续跑由专项测试覆盖"),
        ("正式 Release",
         "对照未创建" if baseline_release["release_status"] is None else baseline_release["release_status"],
         str(optimized_delivery["release_status"]),
         "优化组由第二次 Run 生成"),
        ("Release 来源完整率", "未创建",
         f"{optimized_delivery['source_completeness_rate'] * 100:.0f}%",
         "每个文件都有来源 Run、产物、合同与验证引用"),
    ]
    table = "\n".join(
        "| " + " | ".join(row) + " |"
        for row in [("指标", "关闭复用对照", "完整优化", "说明"), *rows]
    )
    timing = (
        "单次观察墙钟时间："
        f"优化组 `{wall_median:.3f}` 秒"
        + (f"（最小 `{wall_min:.3f}`，最大 `{wall_max:.3f}`）" if len(samples) > 1 else "")
        + "；关闭复用对照 "
        f"`{baseline_wall_median:.3f}` 秒"
        + (
            f"（最小 `{baseline_wall_min:.3f}`，最大 `{baseline_wall_max:.3f}`）"
            if len(samples) > 1 else ""
        )
        + "。"
    )
    return f"""# WorkFlow 完整贪吃蛇优化基准与对照报告

> 自动生成入口：`scripts/benchmark_workflow_optimization.py`  
> 测试入口：`tests/test_workflow_optimization_benchmark.py`  
> 样本数：{len(samples)}  
> 模式：离线、确定性、脚本化模型提供方；启用 Template Pack v2、Profile Pack、真实本地 Node、Headless Chromium、Canonical Vector、宿主文档渲染与冷复验

## 1. 结论范围

这项基准完整执行一个包含 T1–T4 代码节点和 T5 文档节点的贪吃蛇合同，连续运行同一冻结计划两次，再生成正式 Release。第二次 Run 代表“只改最终文档”的场景。

同一测试还生成一个控制组：保留相同脚本输出、验证器和运行环境，只关闭节点缓存与 primary 验证缓存查询。因此它可以量化“复用能力”带来的固定操作数变化。它不等同于历史版本代码回滚，也不是在线 DeepSeek 的成本或耗时实测。

{table}

{timing} 墙钟时间包含本机临时 SQLite、文件写入、Node/Chromium 子进程与 Release 打包，只适合本机同配置回归；不能外推为真实模型任务 25 分钟目标，也不能据此虚构在线加速比例。

## 2. 阶段时间

| 阶段 | 优化组耗时 |
| --- | ---: |
| 规格签收、规划与冻结（测试夹具合并计时） | {_seconds(optimized['phase_seconds']['spec_plan_and_freeze'])} |
| 第一次执行 Run | {_seconds(optimized['phase_seconds']['first_run'])} |
| 第二次执行 Run | {_seconds(optimized['phase_seconds']['second_run'])} |
| Release 生成 | {_seconds(optimized['phase_seconds']['release'])} |

本基准的模型回复由脚本立即返回，所以大部分耗时可归因于真实宿主检查。真实模型收敛时间需要另行运行在线配对实验，不能复用这里的毫秒数。

## 3. 复用与交付证据

- 第一次 Run 正常执行 T1–T5；文档节点启动前执行一次 primary 验证并写入缓存。
- 第一次 Run 收尾复用刚生成的 primary 结果，但仍从 ZIP 独立执行冷复验。
- 第二次 Run 的 T1–T4 全部命中节点缓存；只有 T5 文档节点调用脚本模型。
- 第二次 Run 的文档预验证与最终 primary 验证命中结果缓存；冷复验仍真实启动 Node、Canonical runner 和 Chromium。
- 最终 Release 包含 {optimized_delivery['release_artifacts']} 个来源完整的文件，其中 {optimized_delivery['rendered_artifacts']} 个模型源文档和 {optimized_delivery.get('rendered_documents', 0)} 个宿主模板文档按 Manifest 完成最终渲染，状态为 `{optimized_delivery['release_status']}`。
- 本场景不人为制造节点超时，因此检查点恢复数为 {optimized_reuse['checkpoint_restores']}；候选和流式检查点在跨工作区恢复的专项测试中验证。

## 4. 与历史 32 版案例的边界对照

| 维度 | 历史贪吃蛇案例记录 | 本次确定性基准 |
| --- | ---: | ---: |
| 签收规格 | 2 版 | {optimized['versions']['spec_revisions']} 版 |
| 冻结计划 | 32 版 | {optimized['versions']['frozen_plan_revisions']} 版 |
| 执行 Run | 37 次（26 成功、11 失败） | {optimized['versions']['execution_runs']} 次（均成功） |
| 最终交付 | 37/37 为 `NOT_DELIVERED` | 1 个 `{optimized_delivery['release_status']}` Release |

历史数据来自 `why-snake-case-took-many-revisions.md`，包含真实模型试错、人工规划草案和平台旧缺陷；本次只重放一个脚本化合同。两者的需求工作量与提供方不同，因此上表只说明结构变化，不计算“11 小时缩短为多少秒”之类误导性倍数。

## 5. 复现

```powershell
.\\.venv\\Scripts\\python.exe scripts\\benchmark_workflow_optimization.py --repeat 1
```

结果 JSON 默认写入 `.tmp/workflow-optimization-benchmark.json`。增加 `--repeat` 会启动独立项目和数据库重复采样，并在报告中补充墙钟时间范围；模型调用、复用节点和 Canonical 次数应保持一致，浏览器进程启动次数可能因仅针对启动失败的有限重试而变化。
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument(
        "--output", type=Path,
        default=ROOT / ".tmp" / "workflow-optimization-benchmark.json",
    )
    parser.add_argument(
        "--report", type=Path,
        default=ROOT / "docs" / "reports" / "workflow-optimization-benchmark.md",
    )
    parser.add_argument("--no-report", action="store_true")
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be positive")

    output = args.output if args.output.is_absolute() else ROOT / args.output
    report = args.report if args.report.is_absolute() else ROOT / args.report
    # Keep the transient project below a one-character workspace prefix.
    # Chromium creates deeply nested profile files and the ordinary pytest
    # basetemp under a descriptive repository directory can cross Windows'
    # legacy path limit before Chrome publishes DevToolsActivePort.
    transient_root = ROOT / ".tmp"
    transient_root.mkdir(parents=True, exist_ok=True)
    samples = []
    for index in range(args.repeat):
        with TemporaryDirectory(prefix="b", dir=transient_root) as temporary:
            samples.append(_run_sample(index, output, Path(temporary)))
    bundle = {
        "schema_version": "workflow-optimization-benchmark/v1",
        "benchmark_kind": "offline-deterministic-scripted-provider",
        "repeat": len(samples),
        "samples": samples,
    }
    output.write_text(
        json.dumps(bundle, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if not args.no_report:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(_report(bundle), encoding="utf-8")
    print(f"wrote {output}")
    if not args.no_report:
        print(f"wrote {report}")


if __name__ == "__main__":
    main()
