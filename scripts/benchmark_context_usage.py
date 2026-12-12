"""Reproduce phase 4.1 measurements locally, using SimulationProvider exclusively."""

import argparse
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.discussions.routes import build_service, install
from scripts.benchmark_initial_draft import SCENARIOS, Scenario, measure


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    os.environ.update(DISCUSSION_AGENT_MODE="simulation", DISCUSSION_INITIAL_DRAFT_MODE="draft_first",
                      DISCUSSION_INITIAL_CONSTRAINTS="[]", DISCUSSION_ROUTING_MODE="shadow")
    history = Scenario(SCENARIOS["enterprise"].idea, tuple(
        f"阶段 {index} 补充验收目标：{section}。"
        "内部角色只能访问授权业务范围。交付阶段按部门核对失败记录、重试行为和最小权限。"
        for index, section in enumerate(("采购", "入库", "审批", "审计", "导入", "对账", "结算", "权限"), 1)
    ))
    cases = (
        ("simple", SCENARIOS["internal"], 0), ("medium", SCENARIOS["approval"], 0),
        ("large", SCENARIOS["enterprise"], 0), ("review_revisions", SCENARIOS["campus"], 2),
        ("input_changes", SCENARIOS["revisions"], 0), ("long_history", history, 0),
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8") as stream:
        for name, scenario, rounds in cases:
            if name == "large":
                os.environ["DISCUSSION_SIMULATE_DIVERGENCE"] = "tradeoff"
            else:
                os.environ.pop("DISCUSSION_SIMULATE_DIVERGENCE", None)
            with TemporaryDirectory() as directory:
                service = build_service(Path(directory) / "context.sqlite3")
                app = FastAPI()
                install(app, service, with_agents=True, with_export=True)
                with TestClient(app) as client:
                    result = measure(client, service, scenario, review_rounds=rounds, include_prompt_metrics=True)
            result.pop("first_design")
            row = {"scenario": name, "provider": "simulation", **result}
            print(json.dumps(row, ensure_ascii=False), file=stream, flush=True)
            print(name, row["total_calls"], row["status"], row["review"], flush=True)


if __name__ == "__main__":
    main()
