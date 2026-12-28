from copy import deepcopy
import unittest
from types import SimpleNamespace

from discussion_orchestration import DiscussionEngine, MessageKind, Role, SessionStatus
from spec_handoff import sign_off

from backend.discussions import directed
from backend.discussions.agent_execution import AgentExecution
from backend.discussions.schemas import UserInteraction
from backend.initial_drafts.clarification import ClarificationPolicy, classify_question
from backend.initial_drafts.collaboration import plan_working_topics
from backend.initial_drafts.contracts import (
    ClarificationQuestion, HardConstraint, WorkingDraft, WorkingDraftContent, working_draft_id, working_module_id,
)
from backend.initial_drafts.generation import InitialDraftOutput, InitialDraftTask, prepare_working_draft
from backend.initial_drafts.policy import DraftPolicy
from backend.initial_drafts.template import DEFAULT_SOFTWARE_TEMPLATE, DraftTemplate, TemplateField
from backend.initial_drafts.validation import EvidenceContext, InitialDraftQualityGate, SemanticFinding


def item(item_id, text, status="proposed", source_seqs=(), **details):
    return {"id": item_id, "text": text, "status": status, "source_seqs": source_seqs, **details}


def question(index, category):
    return ClarificationQuestion(
        question_id=f"Q-{index}", question=f"需要确认问题 {index} 吗？", category=category,
        reason="影响相关业务决策", source_seqs=(1,),
    )


class WorkingDraftPolicyTest(unittest.TestCase):
    def setUp(self):
        self.gate = InitialDraftQualityGate()
        self.user_constraint = HardConstraint(id="C-1", text="首版只服务总部", origin="user", source_seqs=(1,))
        self.enterprise_constraint = HardConstraint(id="C-2", text="预约记录须保留审计轨迹",
                                                    origin="enterprise", rule_ref="enterprise.audit")
        self.context = EvidenceContext(
            session_id="session", input_version=2, visible_source_seqs=(1, 2, 3), confirmed_source_seqs=(1,),
            required_constraints=(self.user_constraint, self.enterprise_constraint),
        )
        self.bookings = working_module_id("session", "booking")
        self.calendar = working_module_id("session", "calendar")
        self.raw = {
            "session_id": "session", "draft_id": working_draft_id("session", 2, 1),
            "input_version": 2, "revision": 1, "source_seqs": [1, 2],
            "template_ref": {"id": "software-design", "version": 1},
            "policy_ref": {"id": "outline-first", "version": 1},
            "created_at": "2026-11-28T03:15:00Z",
            "content": {
                "product_name": "会议室预约",
                "positioning": item("POSITION", "为总部人员提供会议室预约"),
                "goals": [item("G-1", "查询空闲并预约会议室", "confirmed", (1,))],
                "actors": [item("A-1", "总部人员")],
                "scenarios": [item("S-1", "预约例会", actor_ids=["A-1"], trigger="组织例会", outcome="预订一个时段")],
                "modules": [
                    item(self.bookings, "处理预约和冲突", name="预约", depends_on=[self.calendar]),
                    item(self.calendar, "返回可用时段", name="日历"),
                ],
                "business_flows": [item("FLOW-1", "完成预约", steps=[
                    item("STEP-1", "查询时段", module_id=self.calendar, actor_id="A-1", outcome="显示空闲时段"),
                    item("STEP-2", "提交预约", module_id=self.bookings, actor_id="A-1", outcome="返回预约结果"),
                ])],
                "scope_in": [item("IN-1", "查询和预约")],
                "boundaries": [item("B-1", "仅提供总部房间")],
                "constraints": [self.user_constraint.model_dump(mode="json"), self.enterprise_constraint.model_dump(mode="json")],
                "suggestions": [item("P-1", "冲突时显示备选时段")],
                "assumptions": [item("H-1", "平均提前一周安排例会", "assumed", (2,))],
            },
        }

    def evaluate(self, raw=None, **kwargs):
        return self.gate.evaluate(self.raw if raw is None else raw, self.context, **kwargs)

    def test_complete_draft_and_stable_ids(self):
        draft = WorkingDraft.model_validate(self.raw)
        self.assertEqual(WorkingDraft.model_validate_json(draft.model_dump_json()), draft)
        self.assertEqual(self.evaluate(draft).status, "PASS")
        self.assertEqual(working_module_id("session", "booking"), self.bookings)
        self.assertNotEqual(working_module_id("other", "booking"), self.bookings)
        self.assertNotEqual(working_draft_id("session", 2, 2), draft.draft_id)
        self.assertEqual(draft.as_working_revision().working_schema_version, 2)

    def test_required_field_reports_a_path_and_repair(self):
        del self.raw["content"]["business_flows"]
        result = self.evaluate()
        finding, = result.findings
        self.assertEqual((result.status, finding.rule_id, finding.path),
                         ("INVALID", "template.required", "/content/business_flows"))
        self.assertTrue(finding.suggestion)
        self.assertFalse(result.can_publish)

    def test_duplicate_module_ids_are_rejected(self):
        self.raw["content"]["modules"].append(deepcopy(self.raw["content"]["modules"][0]))
        self.assertIn("modules.duplicate_id", {item.rule_id for item in self.evaluate().findings})

    def test_unknown_references_and_cycles_are_rejected(self):
        self.raw["content"]["modules"][1]["depends_on"] = [self.bookings]
        self.raw["content"]["business_flows"][0]["steps"][0]["module_id"] = "unknown"
        self.raw["content"]["open_questions"] = [question(1, "deferred").model_dump() | {"affected_modules": ("unknown",)}]
        findings = self.evaluate().findings
        self.assertIn("modules.cycle", {item.rule_id for item in findings})
        self.assertEqual(sum(item.rule_id == "reference.unknown_id" for item in findings), 2)

    def test_assumptions_and_unverified_confirmation_are_rejected(self):
        self.raw["content"]["assumptions"][0]["status"] = "confirmed"
        self.assertEqual(self.evaluate().findings[0].path, "/content/assumptions/0/status")
        self.raw["content"]["assumptions"][0]["status"] = "assumed"
        self.raw["content"]["goals"][0]["source_seqs"] = [2]
        self.assertIn("evidence.confirmation_required", {item.rule_id for item in self.evaluate().findings})

    def test_evidence_must_be_visible_and_indexed(self):
        self.raw["content"]["business_flows"][0]["steps"][1]["source_seqs"] = [999]
        self.raw["content"]["modules"][0]["source_seqs"] = [3]
        rules = {item.rule_id for item in self.evaluate().findings}
        self.assertEqual(rules, {"evidence.invalid_reference", "evidence.not_in_draft"})

    def test_generation_indexes_visible_item_sources_without_accepting_unknown_sources(self):
        request = SimpleNamespace(
            session_id="session", input_version=2, messages=(),
            initial_task=InitialDraftTask(snapshot_ref="snapshot", template=DEFAULT_SOFTWARE_TEMPLATE,
                                         policy=DraftPolicy(), evidence=self.context),
        )
        step = self.raw["content"]["business_flows"][0]["steps"][1]
        step["source_seqs"] = [3]
        output = InitialDraftOutput(action="CREATE_OUTLINE", text="初稿", source_seqs=(1, 2),
                                    content=self.raw["content"])
        draft, result = prepare_working_draft(request, output)
        self.assertTrue(result.can_publish)
        self.assertEqual(draft.source_seqs, (1, 2, 3))

        step["source_seqs"] = [999]
        invalid = InitialDraftOutput(action="CREATE_OUTLINE", text="初稿", source_seqs=(1, 2),
                                     content=self.raw["content"])
        draft, result = prepare_working_draft(request, invalid)
        self.assertFalse(result.can_publish)
        self.assertNotIn(999, draft.source_seqs)
        self.assertIn("evidence.invalid_reference", {finding.rule_id for finding in result.findings})

    def test_generation_preserves_unverified_constraints_as_assumptions(self):
        request = SimpleNamespace(
            session_id="session", input_version=2, messages=(),
            initial_task=InitialDraftTask(snapshot_ref="snapshot", template=DEFAULT_SOFTWARE_TEMPLATE,
                                         policy=DraftPolicy(), evidence=self.context),
        )
        content = self.raw["content"]
        content["constraints"] = [dict(id="unsupported", text="必须采用模型推断的规则",
                                      origin="user", source_seqs=[1])]
        output = InitialDraftOutput(action="CREATE_OUTLINE", text="初稿", source_seqs=(1, 2), content=content)
        draft, report = prepare_working_draft(request, output)
        self.assertTrue(report.can_publish)
        self.assertEqual(draft.content.constraints, self.context.required_constraints)
        self.assertEqual(draft.content.assumptions[-1].status, "assumed")
        self.assertIn("待核实约束", draft.content.assumptions[-1].text)

    def test_versions_and_hard_constraints_cannot_be_omitted_or_invented(self):
        self.raw["input_version"] = 3
        self.raw["draft_id"] = working_draft_id("session", 3, 1)
        self.raw["content"]["constraints"][0]["text"] = "所有办公点"
        self.raw["content"]["constraints"].pop()
        self.assertEqual({item.rule_id for item in self.evaluate().findings},
                         {"draft.snapshot", "constraints.unverified", "constraints.missing"})

    def test_incremental_update_and_delete_are_validated_as_a_complete_graph(self):
        base = WorkingDraft.model_validate(self.raw)
        task = InitialDraftTask(
            snapshot_ref="snap-v3", template=DEFAULT_SOFTWARE_TEMPLATE, policy=DraftPolicy(),
            strategy="incremental", base_draft=base, new_source_seqs=(3,),
            evidence=EvidenceContext(session_id="session", input_version=3,
                                     visible_source_seqs=(1, 2, 3), confirmed_source_seqs=(1, 3),
                                     required_constraints=base.content.constraints),
        )
        request = SimpleNamespace(session_id="session", input_version=3, messages=(), initial_task=task)
        changes = [
            dict(operation="update", section="scope_in", item_id="IN-1", source_seqs=[3],
                 item=item("IN-1", "查询、预约及取消")),
            dict(operation="delete", section="suggestions", item_id="P-1", source_seqs=[3]),
        ]
        fields = dict(action="UPDATE_OUTLINE", base_draft_id=base.draft_id, text="更新", source_seqs=(3,))
        draft, report = prepare_working_draft(request, InitialDraftOutput(**fields, changes=changes))
        self.assertTrue(report.can_publish)
        self.assertEqual(draft.content.scope_in[0].id, "IN-1")
        self.assertEqual(draft.content.scope_in[0].text, "查询、预约及取消")
        self.assertEqual(draft.content.suggestions, ())

        changes.append(dict(operation="delete", section="modules", item_id=self.bookings, source_seqs=[3]))
        _, report = prepare_working_draft(request, InitialDraftOutput(**fields, changes=changes))
        self.assertFalse(report.can_publish)
        self.assertIn("reference.unknown_id", {finding.rule_id for finding in report.findings})

    def test_template_can_require_additional_content(self):
        extension = TemplateField(id="support_window", kind="text", title="支持窗口", description="明确支持工作时段。",
                                  required=True, level=2)
        template = DraftTemplate(ref={"id": "support-design", "version": 1},
                                 fields=(*DEFAULT_SOFTWARE_TEMPLATE.fields, extension))
        self.raw["template_ref"] = template.ref.model_dump()
        finding, = self.evaluate(template=template).findings
        self.assertEqual(finding.path, "/content/custom_sections/support_window")
        self.raw["content"]["custom_sections"] = {"support_window": "工作日"}
        self.assertEqual(self.evaluate(template=template).status, "PASS")
        self.raw["content"]["custom_sections"]["support_window"] = ["工作日"]
        self.assertEqual(self.evaluate(template=template).findings[0].rule_id, "template.field_type")

    def test_non_blocking_questions_and_semantic_findings_allow_publication(self):
        self.raw["content"]["open_questions"] = [question(1, "deferred"), question(2, "important")]
        self.assertEqual(self.evaluate().status, "PASS_WITH_WARNINGS")
        finding = SemanticFinding(criterion="risk_coverage", path="/content/risks",
                                  message="需补查并发风险", suggestion="追加失败路径")
        result = self.evaluate(semantic_findings=(finding,))
        self.assertTrue(result.can_publish)
        self.assertTrue(all(not item.blocks_publication for item in result.findings))

    def test_clarification_budget_blocks_without_inventing_answers(self):
        blockers = tuple(question(index, "blocking") for index in range(1, 5))
        policy = DraftPolicy()
        plan = policy.plan((*blockers, question(5, "important"), question(6, "deferred")))
        self.assertEqual((plan.generation_mode, plan.specialist_review_timing), ("outline_first", "after_outline"))
        self.assertEqual(plan.clarification.ask_now, blockers[:3])
        self.assertEqual(plan.clarification.unasked_blocking, blockers[3:])
        self.assertEqual(plan.clarification.after_draft, (question(5, "important"),))
        custom = ClarificationPolicy(max_initial_questions=1).plan(blockers, asked_ids=("Q-1",))
        self.assertFalse(custom.ask_now)
        self.assertEqual(custom.waiting_on, blockers[:1])
        self.assertTrue(custom.publication_blocked)
        self.assertIn("额度", custom.pause_reason)
        self.assertEqual(classify_question(prevents_safe_outline=False, affects_important_decision=False), "deferred")
        self.assertEqual(classify_question(prevents_safe_outline=False, affects_important_decision=True), "important")
        self.assertEqual(classify_question(prevents_safe_outline=True, affects_important_decision=True), "blocking")

    def test_preidentified_blocker_cannot_be_dropped_or_downgraded(self):
        context = EvidenceContext.model_validate({**self.context.model_dump(),
                                                  "pending_questions": (question(1, "blocking"),)})
        self.assertEqual(self.gate.evaluate(self.raw, context).status, "BLOCKED")
        self.raw["content"]["open_questions"] = [question(1, "deferred")]
        result = self.gate.evaluate(self.raw, context)
        self.assertFalse(result.can_publish)
        self.assertIn("clarification.unresolved_blocker", {item.rule_id for item in result.findings})

    def test_working_artifact_cannot_be_approved_or_signed(self):
        draft = WorkingDraft.model_validate(self.raw)
        self.raw["lifecycle"] = "approved"
        self.assertEqual(self.evaluate().status, "INVALID")
        revision = draft.as_working_revision()
        self.assertFalse(revision.current)
        session = DiscussionEngine().create_session(session_id="session", project_id="project", idea="预约")
        session.status = SessionStatus.AWAITING_CONFIRMATION
        session.input_version = 2
        # Simulate accidental placement in the formal candidate collection.
        revision.current = True
        session.drafts.append(revision)
        result = sign_off(session, draft_id=draft.draft_id, input_version=2)
        self.assertFalse(result.ok)
        self.assertIn("工作草稿", result.findings[0].message)

    def test_directed_module_pins_related_flow_step_evidence(self):
        self.raw["content"]["business_flows"][0]["steps"][0]["source_seqs"] = [2]
        engine = DiscussionEngine()
        session = engine.create_session(session_id="session", project_id="project", idea="预约")
        session.status = SessionStatus.DISCUSSING
        session.input_version = 2
        session.initial_draft = WorkingDraft.model_validate(self.raw).as_working_revision()
        engine._append(session, Role.ARCHITECT, MessageKind.STATEMENT, "先按权限过滤可见时段。")
        request = UserInteraction(interaction_type="focused_analysis", content="检查可用时段依据",
                                  target_role="architect", draft_item_id=self.calendar,
                                  expected_input_version=2, expected_state_version=1)
        directed.enqueue(engine, session, request, "analysis", [])

        entry = session.directed_tasks["analysis"]
        job = AgentExecution()._directed_job(session, entry)
        self.assertIn(2, entry.task.message_seqs)
        self.assertIn(2, job.request.protected_source_seqs)
        flow = next(item for item in job.request.working_review.entries if item.target_id == "FLOW-1")
        self.assertEqual(flow.content["steps"][0]["source_seqs"], [2])


def working_topic_case(modules, **fields):
    return WorkingDraftContent.model_validate({
        "goals": [{"id": "goal", "text": "验证首版关键行为", "status": "proposed"}],
        "modules": [{"id": module_id, "name": module_id, "text": module_id, "status": "proposed", **module}
                    for module_id, module in modules.items()],
        **fields,
    })


OPENING_TOPIC = {
    "topic_id": "T1", "title": "首版目标", "question": "确认首版范围",
    "required_roles": ["product", "architect", "designer"],
    "draft_refs": ["goal"],
}


def test_few_modules_with_a_linked_blocking_risk_get_explicit_coverage():
    content = working_topic_case({
        "charge": {"risk_ids": ["duplicate-charge"], "interfaces": ["确认交易号和扣款结果"]},
        "refund": {"depends_on": ["charge"]},
    }, risks=[{"id": "duplicate-charge", "text": "同一交易重试不得重复扣款", "status": "open"}],
       open_questions=[{"question_id": "retry-rule", "question": "何时拒绝重试？", "category": "blocking",
                        "affected_modules": ["charge"], "reason": "重复扣款会破坏资金一致性"}])
    plan = plan_working_topics(content, OPENING_TOPIC, enabled=True)
    coverage = {ref for item in plan for ref in item["draft_refs"]}
    assert {"goal", "charge", "refund", "duplicate-charge", "retry-rule"} <= coverage
    critical = next(item for item in plan if "duplicate-charge" in item["draft_refs"])
    assert critical["required_roles"] == ["product", "architect"]
    assert "designer" in plan[0]["required_roles"]


def test_homogeneous_modules_with_the_same_confirmed_scenario_stay_together():
    content = working_topic_case(
        {f"register-{index}": {"scenario_ids": ["same-intake"]} for index in range(5)},
        actors=[{"id": "staff", "text": "前台", "status": "confirmed"}],
        scenarios=[{"id": "same-intake", "text": "统一登记", "status": "confirmed",
                    "actor_ids": ["staff"], "trigger": "提交登记", "outcome": "显示成功"}],
    )
    plan = plan_working_topics(content, OPENING_TOPIC, enabled=True)
    assert len(plan) == 1
    assert {"goal", "same-intake", *(module.id for module in content.modules)} <= set(plan[0]["draft_refs"])


def test_technical_topics_cover_risk_and_dependencies_with_relevant_roles():
    content = working_topic_case({
        "ingest": {"interfaces": ["上传和索引"], "scenario_ids": ["upload"]},
        "isolation": {"boundary_ids": ["tenant-boundary"], "interfaces": ["过滤租户"], "risk_ids": ["data-scope"]},
        "retrieve": {"depends_on": ["ingest", "isolation"], "interfaces": ["检索与引用"]},
        "agent": {"depends_on": ["retrieve"], "scenario_ids": ["approve-tool"], "risk_ids": ["recover"]},
    }, actors=[{"id": "member", "text": "租户成员", "status": "confirmed"}],
       scenarios=[{"id": key, "text": title, "status": "confirmed", "actor_ids": ["member"],
                   "trigger": "提交操作", "outcome": "显示结果"}
                  for key, title in (("upload", "导入"), ("approve-tool", "授权工具"))],
       boundaries=[{"id": "tenant-boundary", "text": "仅可访问本租户数据", "status": "confirmed"}],
       risks=[{"id": "data-scope", "text": "检索不可跨租户", "status": "open"},
              {"id": "recover", "text": "工具调用中断后按授权恢复", "status": "open"}],
       constraints=[{"id": "local-deploy", "text": "内网部署", "origin": "user", "source_seqs": [1]}])
    plan = plan_working_topics(content, OPENING_TOPIC, enabled=True)
    refs = {ref for item in plan for ref in item["draft_refs"]}
    assert {"goal", "ingest", "isolation", "retrieve", "agent", "tenant-boundary",
            "data-scope", "recover", "approve-tool", "local-deploy"} <= refs
    positions = {ref: index for index, item in enumerate(plan) for ref in item["draft_refs"]}
    assert positions["isolation"] <= positions["retrieve"] <= positions["agent"]
    isolation = next(item for item in plan if "tenant-boundary" in item["draft_refs"])
    assert "architect" in isolation["required_roles"]
    interaction = next(item for item in plan if "approve-tool" in item["draft_refs"])
    assert "designer" in interaction["required_roles"]


def test_unknown_dependencies_stay_in_one_topic_with_explanation():
    content = working_topic_case({
        "orders": {"depends_on": ["not-yet-defined"], "risk_ids": ["failed-payment"]},
        "inventory": {},
    }, risks=[{"id": "failed-payment", "text": "付款失败后释放库存", "status": "open"}])
    topic, = plan_working_topics(content, OPENING_TOPIC, enabled=True)
    assert {"orders", "inventory", "failed-payment"} <= set(topic["draft_refs"])
    assert "依赖" in topic["question"]


def test_shared_flow_keeps_later_topic_waiting_for_authorization():
    content = working_topic_case({
        "access": {"risk_ids": ["auth-risk"]},
        "delivery": {},
    }, actors=[{"id": "member", "text": "成员", "status": "confirmed"}],
       risks=[{"id": "auth-risk", "text": "无授权时不允许交付", "status": "open"}],
       business_flows=[{"id": "restricted-delivery", "text": "授权后交付", "status": "confirmed",
                        "steps": [{"id": key, "text": key, "status": "confirmed", "module_id": key,
                                   "actor_id": "member", "outcome": "进入下一步"}
                                  for key in ("access", "delivery")]}])
    opening = {**OPENING_TOPIC, "required_roles": ["product", "designer"]}
    _, access, delivery = plan_working_topics(
        content, opening, enabled=True, allowed_roles=("product", "designer", "architect"),
    )
    assert "architect" in access["required_roles"]
    assert "restricted-delivery" in access["draft_refs"] and "restricted-delivery" in delivery["draft_refs"]
    assert access["topic_id"] in delivery["depends_on"]
    _, limited, _ = plan_working_topics(content, opening, enabled=True, allowed_roles=("product", "designer"))
    assert "architect" not in limited["required_roles"]
    _, pinned, _ = plan_working_topics(
        content, {**opening, "role_scope": ["product", "designer"]}, enabled=True,
        allowed_roles=("product", "designer", "architect"),
    )
    assert pinned["role_scope"] == ["product", "designer"]
    assert "architect" not in pinned["required_roles"]


def test_unlinked_global_risks_remain_visible_in_a_single_topic():
    content = working_topic_case(
        {"entry": {}, "export": {}},
        risks=[{"id": "cross-tenant", "text": "禁止跨租户访问", "status": "open"}],
        open_questions=[{"question_id": "approval-rule", "question": "谁可以批准导出？", "category": "blocking",
                         "reason": "需要确认授权范围"}],
    )
    topic, = plan_working_topics(content, OPENING_TOPIC, enabled=True)
    assert {"goal", "cross-tenant", "approval-rule"} <= set(topic["draft_refs"])


def confirmed_local_flow_case():
    confirmed = {"status": "confirmed", "source_seqs": [1]}
    return working_topic_case(
        {
            "entry": confirmed,
            "listing": {**confirmed, "depends_on": ["storage"], "interacts_with": ["entry", "recovery"]},
            "storage": confirmed,
            "recovery": {**confirmed, "depends_on": ["storage"]},
        },
        goals=[item("goal", "完成单机登记", **confirmed)],
        actors=[item("operator", "操作人员", **confirmed)],
        scenarios=[item("offline", "离线登记", **confirmed, actor_ids=["operator"],
                        trigger="提出登记", outcome="显示记录")],
        business_flows=[
            item("save", "录入并保存", **confirmed, steps=[
                item(f"save-{key}", key, **confirmed, module_id=key, actor_id="operator", outcome="继续")
                for key in ("entry", "storage", "listing")
            ]),
            item("read-failure", "读取失败", **confirmed, steps=[
                item("lock", "保留最后的记录", **confirmed, module_id="recovery", actor_id="operator",
                     outcome="进入只读状态")
            ]),
        ],
        scope_in=[item("local-scope", "只在单机登记和查询", **confirmed)],
        scope_out=[item("no-sync", "不提供跨设备同步", **confirmed)],
        boundaries=[item("no-fallback", "读取失败时保持原状态", **confirmed)],
        risks=[item("invalid-data", "损坏的原始记录必须保留", "open", [1])],
        open_questions=[question(1, "important"), question(2, "deferred")],
    )


def test_single_workflow_with_evidenced_local_recovery_keeps_one_topic():
    content = confirmed_local_flow_case()
    opening = {**OPENING_TOPIC, "draft_refs": ["storage", "goal"], "role_scope": OPENING_TOPIC["required_roles"]}

    plan = plan_working_topics(content, opening, enabled=True, allowed_roles=opening["role_scope"])

    assert len(plan) == 1
    refs = plan[0]["draft_refs"]
    assert plan[0] == {**opening, "draft_refs": refs}
    assert set(refs) == {
        "storage", "goal", "invalid-data", "entry", "save", "listing", "recovery", "read-failure",
        "operator", "offline", "no-fallback", "Q-1", "Q-2", "local-scope", "no-sync",
    }


def test_connected_local_workflow_with_a_global_blocker_still_splits():
    content = confirmed_local_flow_case()
    blocker = question(3, "blocking")
    content = content.model_copy(update={"open_questions": (*content.open_questions, blocker)})

    plan = plan_working_topics(content, OPENING_TOPIC, enabled=True)

    assert len(plan) > 1
    assert blocker.question_id in plan[0]["draft_refs"]


def test_separate_workflow_still_splits_with_one_actor():
    content = confirmed_local_flow_case()
    modules = tuple(
        module.model_copy(update={"depends_on": (), "interacts_with": ()}) for module in content.modules
    )

    plan = plan_working_topics(content.model_copy(update={"modules": modules}), OPENING_TOPIC, enabled=True)

    assert len(plan) > 1
    assert any("read-failure" in topic["draft_refs"] for topic in plan[1:])


def test_shared_prerequisite_does_not_merge_separate_workflows():
    content = confirmed_local_flow_case()
    modules = tuple(module.model_copy(update={"interacts_with": ()}) for module in content.modules)

    plan = plan_working_topics(content.model_copy(update={"modules": modules}), OPENING_TOPIC, enabled=True)

    assert len(plan) > 1
    assert any("read-failure" in topic["draft_refs"] for topic in plan[1:])


def _browser_workflow_case():
    content = confirmed_local_flow_case()
    confirmed = {"status": "confirmed", "source_seqs": [1]}
    raw = content.model_dump(mode="json")
    raw["scope_in"].append(item("acceptance-pending", "后续独立执行验收。", "open"))
    raw["boundaries"].append(item("design-detail", "模块实现细节后续补充。", "open"))
    raw["constraints"] = [
        {"id": "local-delivery", "text": "同一浏览器的 localhost 静态页，以 localStorage 保留记录。",
         "origin": "user", "source_seqs": [1]},
        {"id": "no-network", "text": "首版无账号、外网、外部同步。", "origin": "user", "source_seqs": [1]},
    ]
    raw["external_dependencies"] = [
        item("browser-storage", "依赖浏览器 localStorage 作为唯一持久化载体。", **confirmed),
        item("loopback", "依赖用户在同一浏览器的 localhost 静态页访问；不依赖外网、账号服务或外部同步服务。", **confirmed),
        item("browser-support", "假设：用户使用支持 localStorage 且允许静态页本地访问的常见浏览器。", "assumed"),
        item("browser-reload", "依赖用户通过重新加载页面来解除读取失败后的操作锁定。", "assumed"),
    ]
    raw["modules"][-1].update(
        interfaces=["向列表返回读取结果。"],
        acceptance_criteria=["读取失败时只显示最后可读状态，重新加载成功后解除锁定。"],
        boundary_ids=["no-fallback"], risk_ids=["invalid-data"], scenario_ids=["offline"],
        external_dependency_ids=["browser-storage", "loopback", "browser-reload"],
    )
    for flow in raw["business_flows"]:
        flow.update(status="proposed", source_seqs=[])
    return WorkingDraftContent.model_validate(raw)


def test_confirmed_browser_workflow_keeps_runtime_references_in_one_topic():
    content = _browser_workflow_case()

    plan = plan_working_topics(content, OPENING_TOPIC, enabled=True)

    assert len(plan) == 1
    assert {"browser-storage", "loopback", "browser-support", "browser-reload", "invalid-data", "acceptance-pending",
            "design-detail", "no-network", "read-failure"} <= set(plan[0]["draft_refs"])


def test_confirmed_browser_workflow_with_remote_integration_still_splits():
    content = _browser_workflow_case()
    dependency = content.external_dependencies[0]
    dependency = dependency.model_copy(update={"text": dependency.text + "另需调用远程认证 API。"})
    content = content.model_copy(update={"external_dependencies": (dependency, *content.external_dependencies[1:])})

    plan = plan_working_topics(content, OPENING_TOPIC, enabled=True)

    assert len(plan) > 1
    assert any(dependency.id in topic["draft_refs"] for topic in plan[1:])


def test_confirmed_connected_workflow_needs_no_specific_runtime():
    content = _browser_workflow_case()
    modules = tuple(module.model_copy(update={"external_dependency_ids": ()}) for module in content.modules)
    content = content.model_copy(update={"constraints": (), "external_dependencies": (), "modules": modules})

    plan = plan_working_topics(content, OPENING_TOPIC, enabled=True)

    assert len(plan) == 1
    assert {"invalid-data", "read-failure", "no-fallback"} <= set(plan[0]["draft_refs"])


def test_confirmed_local_action_connected_by_interaction_keeps_evidence_in_one_topic():
    content = confirmed_local_flow_case()
    entry = content.modules[0].model_copy(update={
        "id": "mark", "text": "标记完成", "name": "标记", "interacts_with": ("listing",),
        "acceptance_criteria": ("列表可核实标记结果",),
    })
    for changes, together in [({}, True), ({"acceptance_criteria": ()}, False),
                              ({"interacts_with": ()}, False), ({"status": "proposed"}, False)]:
        case = content.model_copy(update={"modules": (*content.modules, entry.model_copy(update=changes))})
        plan = plan_working_topics(case, OPENING_TOPIC, enabled=True)
        assert (len(plan) == 1) is together
        assert "mark" in set().union(*(set(topic["draft_refs"]) for topic in plan))


def test_confirmed_low_risk_scope_shares_first_module_meeting_without_losing_dependencies():
    draft = confirmed_local_flow_case()
    mods = tuple(mod.model_copy(update={"interacts_with": ()}) for mod in draft.modules)
    content = draft.model_copy(update={"modules": mods, "risks": (), "open_questions": ()})
    plan = plan_working_topics(content, OPENING_TOPIC, enabled=True)
    assert len(plan) == 2
    assert {"entry", "storage", "goal"} <= set(plan[0]["draft_refs"])
    assert {"listing", "recovery"} <= set(plan[1]["draft_refs"])
    assert plan[1]["depends_on"] == [plan[0]["topic_id"]]
    assert plan[0]["required_roles"] == OPENING_TOPIC["required_roles"]
    for change in (dict(risks=draft.risks), dict(open_questions=draft.open_questions),
                   dict(modules=(mods[0].model_copy(update={"status": "proposed"}), *mods[1:]))):
        assert len(plan_working_topics(content.model_copy(update=change), OPENING_TOPIC, enabled=True)) == 3
