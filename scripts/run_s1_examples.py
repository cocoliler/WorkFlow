"""Run one isolated real-model example or verify a submitted local project."""
import argparse
import json
import os
from pathlib import Path
import sys
from time import monotonic, sleep
from uuid import UUID, uuid4

from dotenv import load_dotenv
import httpx
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from spec_handoff.export import content_hash

CASES = json.loads(Path(__file__).with_name("s1_examples.json").read_text(encoding="utf-8"))


def get(client, path):
    response = client.get(path)
    response.raise_for_status()
    return response.json()


def post(client, path, **payload):
    response = client.post(path, json=payload, headers={"Idempotency-Key": str(uuid4())})
    response.raise_for_status()
    return response.json()


def verify(client, project, expected_draft=None):
    base = f"/api/v1/projects/{project}/spec-revisions"
    revisions = get(client, base)
    if not revisions:
        raise SystemExit("项目尚无签收版本")
    revision = max(revisions, key=lambda row: row["revision"])
    data = get(client, f"{base}/{revision['id']}/planning-input")
    submission = data["submission"]
    digest = content_hash(data["spec_content"])
    if not (submission["status"] == "SUCCEEDED"
            and submission["spec_revision_id"] == revision["id"] == data["revision"]["id"]
            and str(project) == revision["project_id"] == submission["project_id"]
            and (not expected_draft or revision["draft_id"] == expected_draft)
            and data["spec_content"] == revision["content"]
            and digest == revision["content_hash"] == submission["content_hash"] == data["signoff"]["content_hash"]):
        raise SystemExit("交接回执、签收版本和规划输入不一致")
    print(f"交接成功，规划读取 {len(revision['content']['requirements'])} 条需求，SHA-256 {digest}")
    return data


def wait_for_first_pass(client, path, timeout=900):
    """Poll only. Never supply answers, retry failed roles or advance a paused session."""
    deadline = monotonic() + timeout
    while True:
        state = get(client, path)
        statuses = {p["status"] for p in state["participants"]}
        if (state["status"] in {"awaiting_confirmation", "paused", "completed", "canceled"}
                or state.get("awaiting_draft_direction") or state.get("waiting_for") in {"none", "user_input"}
                or ("failed" in statuses and not statuses.intersection({"running", "queued"}))):
            return state
        if monotonic() >= deadline:
            raise SystemExit(f"首次运行超时，保留现场。{state['status']} / {state.get('waiting_for')}")
        sleep(1)


def run(case):
    load_dotenv(ROOT / ".env")
    if not os.getenv("DEEPSEEK_API_KEY", "").strip():
        raise SystemExit("请先在本机 .env 中配置 DEEPSEEK_API_KEY")
    os.environ.update(DISCUSSION_AGENT_MODE="real", DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT="1")
    from backend.main import create_app

    folder = ROOT / ".tmp" / "s1" / f"{case}-{uuid4().hex[:10]}"
    folder.mkdir(parents=True)
    db = folder / "flow.sqlite3"
    print(f"本次独立数据库 {db}", flush=True)
    with TestClient(create_app(db)) as client:
        project = post(client, "/api/v1/projects", name=CASES[case]["name"])["id"]
        print(f"项目 {project}", flush=True)
        created = post(client, f"/api/v1/projects/{project}/discussions", idea=CASES[case]["idea"])
        path = "/api/v1/discussions/" + created["id"]
        state = wait_for_first_pass(client, path)
        print(state["status"], state["usage"]["calls"], state["usage"]["tokens"])
        if state["agent_mode"] != "real" or not (state.get("signoff_readiness") or {}).get("can_sign"):
            errors = [p.get("diagnostic") or p.get("error_code") for p in state["participants"] if p["status"] == "failed"]
            raise SystemExit(f"尚未签收，请从工作台继续。{errors or state.get('clarification') or state.get('signoff_readiness')}")
        draft = state["active_draft"]["draft_id"]
        version = state["state_version"]
        report = post(client, path + "/spec-gaps", kind="candidate", depth="handoff_ready",
                      expected_state_version=version, semantic=True)
        if report["semantic_status"] != "complete":
            raise SystemExit(f"语义检查未完成，未签收。{report['semantic_error'] or report['semantic_status']}")
        endpoint = f"{path}/drafts/{draft}/engineering-handoff"
        gate = get(client, endpoint)
        if not (gate["current"] and gate["review_accepted"] and gate["destination_configured"]
                and gate["report_id"] == report["report_id"] and not gate["blockers"]):
            raise SystemExit(f"工程检查未通过，未签收。{[g['description'] for g in gate['blockers']]}")
        result = post(client, path + "/confirm", draft_id=draft, input_version=state["input_version"],
                      expected_state_version=version)
        if not result["decision"]["ok"]:
            raise SystemExit(result["decision"]["message"])
        receipt = post(client, endpoint, action="submit", report_id=report["report_id"],
                       expected_state_version=get(client, path)["state_version"], expected_revision=0)
        if receipt["submission"]["status"] != "SUCCEEDED":
            raise SystemExit("已签收，工程交接未成功")
    with TestClient(create_app(db)) as client:
        data = verify(client, project, draft)
        (folder / "planning-input.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--run", choices=CASES, help="使用真实模型新建示例，通过检查后自动签收并提交")
    group.add_argument("--verify", type=UUID, help="只读核对本机项目最新签收版本和规划输入")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if args.run:
        run(args.run)
    else:
        with httpx.Client(base_url=f"http://127.0.0.1:{args.port}", trust_env=False, timeout=30) as client:
            verify(client, args.verify)
