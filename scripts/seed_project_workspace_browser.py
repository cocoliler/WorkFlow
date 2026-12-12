"""Create a disposable browser database with the original SE-lib visual fixture."""
import argparse
import json
from pathlib import Path
import sys

from fastapi.testclient import TestClient
from pytest import MonkeyPatch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from backend.main import create_app
from backend.planning import provider
from test_engineering_handoff import check, room
from test_planning_service import await_status, run_job, seed
from test_spec_patch import key, sign


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    args = parser.parse_args()
    if args.database.exists():
        parser.error("give a new path for the disposable database")
    visual = json.loads((ROOT / "tests/fixtures/se-lib-workspace-visual.json").read_text(encoding="utf-8"))
    fixture = args.database.with_suffix(".fixture.json")
    with fixture.open("x", encoding="utf-8") as target:
        json.dump(visual["plan"], target, ensure_ascii=False)
    with MonkeyPatch.context() as patch:
        patch.setenv("DISCUSSION_AGENT_MODE", "simulation")
        patch.setenv("DISCUSSION_INITIAL_DRAFT_MODE", "draft_first")
        patch.setenv("DISCUSSION_AUTO_ENRICH_INITIAL_DRAFT", "0")
        patch.setitem(provider.FIXTURES, "r2-visual", fixture)
        app = create_app(args.database)
        with TestClient(app) as client:
            base, spec = seed(client, app, visual["spec"])
            result = await_status(client, base, run_job(client, base, spec, fixture="r2-visual"))
            assert result["status"] == "SUCCEEDED", result
            project = client.post("/api/v1/projects", json={"name": "工程交接验收"}, headers=key()).json()
            path, candidate = room(client, patch, project_id=project["id"])
            check(client, path, candidate)
            assert sign(client, path, candidate)["decision"]["ok"]


if __name__ == "__main__":
    main()
