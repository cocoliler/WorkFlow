import json
from pathlib import Path

from backend.execution.frontend_design import FRONTEND_DESIGN_GUIDANCE
from backend.execution.frontend_source import inspect_html
from backend.execution.web_entry import PAGE
from backend.planning.pm.prompt import build_prompt
from backend.planning.se_contracts import DesignSpecContent, PlanningConfig, SpecRevision, content_hash
from backend.planning.ui_requirements import frontend_task_issues, ui_design_context


def campus_content():
    spec = json.loads((Path(__file__).resolve().parents[1] / "spec_handoff/samples/campus-meeting.spec.json").read_text(encoding="utf-8"))
    return DesignSpecContent.model_validate(spec)


def task(task_id, target):
    return {"task_id": task_id, "name": task_id, "description": "实现业务功能", "category": "development",
            "stage": "implementation", "priority": "medium", "assigned_role": "developer", "dependencies": [],
            "inputs": [], "deliverables": [{"id": "out", "text": "交付物", "target_path": target}],
            "acceptance_criteria": ["可验收"], "source_requirement_ids": ["R1"], "rationale": "依据需求",
            "assumptions": [], "estimated_effort": None}


class Proposal:
    def __init__(self, tasks):
        from backend.planning.se_contracts import Task
        self.tasks = [Task.model_validate(row) for row in tasks]


def test_ui_requirements_are_derived_from_signed_spec_and_respect_opt_out():
    content = campus_content()
    context = ui_design_context(content)
    assert context["required"] is True
    assert context["deliverable"] == "frontend.html"
    assert any("预约界面" in line for line in context["evidence"])

    shipping = DesignSpecContent.model_validate({
        **content.model_dump(mode="json"),
        "background": "用现成的本地网页 JSON 输入框提交参数，不另建前端。",
        "delivery_requirements": ["运行环境：离线"],
        "technical_constraints": [],
    })
    assert ui_design_context(shipping)["required"] is False


def test_frontend_task_must_be_standalone_and_frontend_hint_reaches_prompt():
    content = campus_content()
    missing = frontend_task_issues(Proposal([task("logic", "logic.py")]), content)
    assert missing[0]["code"] == "FRONTEND_PAGE_MISSING"
    mixed = frontend_task_issues(Proposal([task("ui", "frontend.html"), task("logic", "logic.py")]), content)
    assert mixed == []
    from backend.planning.se_contracts import Task
    bad_task = Task.model_validate({**task("ui", "frontend.html"),
                                    "deliverables": [{"id": "page", "text": "页面", "target_path": "frontend.html"},
                                                     {"id": "logic", "text": "逻辑", "target_path": "logic.py"}]})
    issues = frontend_task_issues(Proposal([bad_task]), content)
    assert issues[0]["code"] == "FRONTEND_TASK_MIXED"

    revision = SpecRevision(id="11111111-1111-4111-8111-111111111111",
                            spec_id="22222222-2222-4222-8222-222222222222", revision=1,
                            content=content, hash=content_hash(content), created_at="2026-11-16T08:00:00Z")
    config = PlanningConfig.model_validate({"model": "test-model", "granularity": "standard",
                                            "planning_constraints": []})
    system, user = build_prompt(revision, config).messages
    assert "ui_design.required=true" in system["content"] and "frontend.html" in system["content"]
    material = json.loads(user["content"])
    assert material["ui_design"]["required"] is True and material["ui_design"]["deliverable"] == "frontend.html"


def test_html_validation_requires_action_endpoint_responsive_and_accessible_controls():
    assert inspect_html(PAGE) is None
    assert inspect_html("<html><title>x</title><style>body{}</style><main><form id=app>"
                        "<textarea></textarea><button></button><script>fetch('/api/action')</script></form></main></html>"
                        )["code"] == "HTML_VIEWPORT_MISSING"
    base = ('<html><head><meta name="viewport" content="width=device-width"><title>x</title><style>body{color:#000}</style>'
            '</head><body><main><form id="app"><label for="a">A</label><input id="a"><button>Go</button></form>'
            '<script>fetch("/api/action")</script></main></body></html>')
    assert inspect_html(base) is None
    assert inspect_html(base.replace('/api/action', '/other'))["code"] == "HTML_ACTION_ENDPOINT_MISSING"
    assert inspect_html(base.replace('<label for="a">A</label>', ''))["code"] == "HTML_ACCESSIBILITY_MISSING"
    assert inspect_html(base.replace('<input id="a"><button>Go</button>', ''))["code"] == "HTML_INTERACTIVE_MISSING"


def test_frontend_design_guidance_requires_product_interface_not_json_console():
    assert "not a developer console" in FRONTEND_DESIGN_GUIDANCE
    for phrase in ("responsive", "aria-live", "POST /api/action", "form id=app", "empty states", "error"):
        assert phrase in FRONTEND_DESIGN_GUIDANCE
