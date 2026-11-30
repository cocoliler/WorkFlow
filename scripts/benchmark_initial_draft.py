"""Compare the discussion-first compatibility path with the working-draft path."""

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.discussions.routes import build_service, install
from backend.initial_drafts.generation import explicit_user_constraints


@dataclass(frozen=True)
class Scenario:
    idea: str
    supplements: tuple[str, ...] = ()


SCENARIOS = {
    "internal": Scenario("名称：库存登记。用户：库管。目标：登记物品出入库并查询库存。约束：首版只用于内部。"),
    "campus": Scenario("名称：校园预约。用户：学生、场馆管理员。目标：查询空闲时段、预约场馆并处理取消。约束：同一场地时段不得重复预约。"),
    "approval": Scenario("名称：费用审批。用户：员工、经理、财务。目标：提交费用申请、按金额审批并记录驳回原因。约束：申请人不能审批自己的申请。"),
    "knowledge": Scenario("名称：企业知识库。用户：员工、知识管理员。目标：发布、搜索、版本比较和归档内部知识。约束：草稿仅对编辑者可见。"),
    "enterprise": Scenario("名称：集团运营平台。用户：采购员、仓管、财务、审计员。目标：覆盖采购、供应商、库存、对账、结算、权限和审计七个模块。约束：首版只在两个事业部试点。"),
    "ambiguous": Scenario("想做个工具", ("名称：访客登记。用户：前台、来访者。目标：登记预约并核对到访身份。约束：只保存来访当日记录。",)),
    "data": Scenario("名称：部门数据台账。用户：资料管理员、审计员。目标：归档资料，按部门查询，并保留访问记录。约束：部门之间不能读取对方数据；约束：审计记录只能追加。"),
    "revisions": Scenario("名称：会议室预约。用户：行政人员。目标：预订会议室，避免重复预约。约束：首版只覆盖总部。", (
        "补充：会议室维护时段不可预约。取消预约后立即释放时段。",
        "补充：支持按楼层查找会议室。约束：每位用户每周最多预约三次。",
    )),
}


def iso(value):
    return datetime.fromisoformat(value)


def headers():
    return {"Idempotency-Key": str(uuid4())}


def tokens(attempts, key):
    values = [row[key] for row in attempts]
    return sum(values) if values and all(value is not None for value in values) else None


def measure(client, service, scenario, *, review_rounds=0, include_prompt_metrics=False):
    started = perf_counter()
    response = client.post(f"/api/v1/projects/{uuid4()}/discussions", json={"idea": scenario.idea}, headers=headers())
    response.raise_for_status()
    sid = response.json()["id"]
    path = f"/api/v1/discussions/{sid}"
    for text in scenario.supplements:
        state = client.get(path).json()
        response = client.post(f"{path}/messages", json={
            "text": text, "substantive": True, "input_version": state["input_version"],
            "expected_state_version": state["state_version"],
            "reply_to_seq": (state["clarification"] or {}).get("message_seq"),
        }, headers=headers())
        response.raise_for_status()
    returns = 0
    for index in range(review_rounds):
        state = client.get(path).json()
        if state["status"] != "awaiting_confirmation" or not state["active_draft"]:
            break
        response = client.post(f"{path}/actions", json={
            "type": "require_changes", "expected_state_version": state["state_version"],
            "payload": {"draft_id": state["active_draft"]["draft_id"], "reason": f"离线基准整改 {index + 1}，补充可观察验收结果。"},
        }, headers=headers())
        response.raise_for_status()
        if not response.json()["decision"]["ok"]:
            break
        returns += 1
    elapsed = round((perf_counter() - started) * 1000)
    state = client.get(path).json()
    session, _ = service.repo.load_state(sid)
    metrics = service.draft_metrics(sid)
    attempts = metrics["attempts"]
    milestones = metrics["milestones"]
    origin = next(item for item in milestones if item["stage"] == "input_received")
    first = next((item for item in milestones if item["stage"] in {"outline_committed", "candidate_frozen"}), None)
    before = [item for item in attempts if first and item["id"] <= first["attempt_high_water"]]
    first_seq = None
    outline = None
    requirements = None
    if first:
        if first["stage"] == "outline_committed":
            outline = service.working_draft(sid, first["subject"])
            first_seq = outline["discussion_seq"]
        else:
            candidate = next(draft for draft in session.drafts if draft.draft_id == first["subject"])
            requirements = candidate.content
            first_seq = next(message.seq for message in session.messages if message.kind.value == "draft")
    messages = [message for message in session.messages if first_seq is None or message.seq < first_seq]
    user_clarifications = [message for message in messages if message.kind.value == "clarification"]
    draft_content = outline["working_draft"]["content"] if outline and outline.get("working_draft") else None
    constraints = explicit_user_constraints(message for message in session.messages
                                            if message.role.value == "user" and message.seq < (first_seq or 0))
    drawn_constraints = set()
    if draft_content:
        drawn_constraints = {item["text"] for item in draft_content["constraints"]}
    elif requirements:
        drawn_constraints = {*requirements.get("development_constraints", []), *requirements.get("technical_constraints", [])}
    result = {
        "first_stage": first["stage"] if first else None,
        "first_commit_ms": round((iso(first["created_at"]) - iso(origin["created_at"])).total_seconds() * 1000) if first else None,
        "first_calls": len(before) if first else None,
        "first_speeches": sum(message.substantive and message.role.value != "user" and message.kind.value != "system"
                              for message in messages) if first else None,
        "round": first["round_no"] if first else None,
        "clarification_turns": len(user_clarifications),
        "clarification_questions": sum(len(message.clarification_questions) for message in user_clarifications),
        "first_input_tokens": tokens(before, "prompt_tokens"),
        "first_output_tokens": tokens(before, "completion_tokens"),
        "input_tokens": tokens(attempts, "prompt_tokens"),
        "output_tokens": tokens(attempts, "completion_tokens"),
        "execution_ms": elapsed,
        "total_calls": len(attempts),
        "working_gate": outline["quality_gate_result"]["status"] if draft_content else None,
        "modules": len(draft_content["modules"]) if draft_content else None,
        "flows": len(draft_content["business_flows"]) if draft_content else None,
        "constraint_matches": len({item.text for item in constraints} & drawn_constraints) if first else None,
        "constraints_in_input": len({item.text for item in constraints}) if first else None,
        "candidate_requirements": len(requirements.get("requirements", ())) if requirements else None,
        "review": state["reviews"][-1]["verdict"] if state["reviews"] else None,
        "status": state["status"],
        "errors": [item["error_code"] for item in attempts if item["error_code"]],
        "diagnostics": [{"task": item["task_kind"], "message": item["diagnostic"]}
                        for item in attempts if item["diagnostic"]],
        "first_design": draft_content or requirements,
    }
    if include_prompt_metrics:
        result["returns"] = returns
        result["cost_usage"] = metrics["cost_usage"]
        result["prompt_attempts"] = [
            {key: attempt.get(key) for key in ("role", "task_kind", "status", "attempt_no", "prompt")}
            for attempt in attempts
        ]
    return result


def load_provider_env():
    dotenv = Path(".env")
    if dotenv.is_file():
        for line in dotenv.read_text(encoding="utf-8-sig").splitlines():
            key, separator, value = line.partition("=")
            if separator and key.strip() in {"DEEPSEEK_API_KEY", "DISCUSSION_MODEL"}:
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=["simulation", "real"], default="simulation")
    parser.add_argument("--scenario", choices=SCENARIOS, action="append")
    parser.add_argument("--workflow", choices=["draft_first", "discussion_first"])
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    if args.provider == "real":
        load_provider_env()
        if not os.environ.get("DEEPSEEK_API_KEY", "").strip():
            parser.error("configure the provider key before running a real benchmark")
    os.environ.update(DISCUSSION_AGENT_MODE=args.provider, DISCUSSION_INITIAL_CONSTRAINTS="[]")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8") as stream:
        for name in args.scenario or SCENARIOS:
            for run in range(1, args.repeat + 1):
                modes = ((args.workflow,) if args.workflow else ("discussion_first", "draft_first") if run % 2
                         else ("draft_first", "discussion_first"))
                for mode in modes:
                    os.environ["DISCUSSION_INITIAL_DRAFT_MODE"] = mode
                    with TemporaryDirectory() as directory:
                        service = build_service(Path(directory) / "bench.sqlite3")
                        app = FastAPI()
                        install(app, service, with_agents=True, with_export=True)
                        with TestClient(app) as client:
                            result = measure(client, service, SCENARIOS[name])
                    row = {"scenario": name, "run": run, "workflow": mode, "provider": args.provider,
                           "model": os.environ.get("DISCUSSION_MODEL", "deepseek-flash") if args.provider == "real" else "simulation",
                           "input": asdict(SCENARIOS[name]), **result}
                    print(json.dumps(row, ensure_ascii=False), file=stream, flush=True)
                    print(name, run, mode, result["first_commit_ms"], result["review"], flush=True)
                    if args.provider == "real" and set(result["errors"]) & {"auth", "PROVIDER_CONFIG", "network"} and not result["first_calls"]:
                        raise SystemExit("Provider access unavailable; partial observations saved.")


if __name__ == "__main__":
    main()
