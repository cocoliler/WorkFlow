"""Versioned diagnostic rules and read-only enrichment reports."""
import re
from collections import Counter
from typing import Literal

from pydantic import Field

from backend.initial_drafts.contracts import ClarificationQuestion, DraftModel, VersionRef
from backend.initial_drafts.delivery import ARTIFACTS, PLATFORMS, explicit_web_delivery, global_network_clauses, positive_delivery_clauses
from backend.initial_drafts.policy import DEFAULT_DRAFT_POLICY, DesignDepth
from backend.initial_drafts.validation import EvidenceContext, InitialDraftQualityGate
from backend.initial_drafts.template import DEFAULT_SOFTWARE_TEMPLATE, MINIMAL_SOFTWARE_TEMPLATE
from spec_handoff.draft import DraftSpec
from spec_handoff.validation import build_report, parent_draft

from .changes import change_identity, draft_revision
from .design_objects import build_index
from .project_design import working_base
from .spec_patch import content_hash

Depth = DesignDepth
Kind = Literal["working_draft", "candidate"]
GapType = Literal["MISSING", "AMBIGUOUS", "UNDERSPECIFIED", "CONFLICT", "UNCOVERED_SCENARIO",
                  "UNTESTABLE", "UNTRACED", "INVALID_REFERENCE", "SCOPE_DRIFT", "FEASIBILITY_RISK", "HANDOFF_GAP"]
DEPTHS = ("outline", "structured", "detailed", "handoff_ready")
RULESET = VersionRef(id="design-gaps", version=17)
ENGINEERING_RULESET = VersionRef(id="engineering-readiness", version=17)
DIMENSIONS = ("goals", "requirements", "scenarios", "flows", "relations", "constraints",
              "acceptance", "traceability", "risks", "handoff")


class GapRule(DraftModel):
    rule_id: str
    category: str
    applicable_object_types: tuple[str, ...]
    applicability_condition: str
    target_depth: Depth
    severity: Literal["blocking", "important", "optional"]
    detection_method: Literal["deterministic", "semantic"] = "deterministic"
    gap_type: GapType
    description: str
    remediation_guidance: str
    capabilities: tuple[str, ...]


class SpecGap(DraftModel):
    gap_id: str
    session_id: str
    draft_id: str
    base_revision: int
    content_hash: str
    rule_id: str
    gap_type: GapType
    target_object_refs: tuple[str, ...]
    severity: Literal["blocking", "important", "optional"]
    confidence: Literal["high", "medium", "low"] = "high"
    description: str
    evidence_refs: tuple[int, ...] = ()
    impact: str
    recommended_action: str
    responsible_capabilities: tuple[str, ...]
    resolution_criteria: str
    status: Literal["open", "deferred", "reopened", "closed", "stale"] = "open"


class EnrichmentSuggestion(DraftModel):
    suggestion_id: str
    related_gap_ids: tuple[str, ...]
    objective: str
    target_object_refs: tuple[str, ...]
    estimated_scope: Literal["local", "review"]
    required_roles: tuple[str, ...]
    expected_improvement: str
    priority: Literal["REQUIRED", "RECOMMENDED", "OPTIONAL", "OUT_OF_SCOPE", "NEEDS_USER"]
    requires_user_confirmation: bool = True


class Observation(DraftModel):
    rule: GapRule
    scope: str
    fingerprint: str
    outcome: Literal["pass", "fail", "pending", "not_applicable"]
    details: str = ""
    targets: tuple[str, ...] = ()
    evidence: tuple[int, ...] = ()


class QualityDimension(DraftModel):
    applicable: int
    passed: int
    failed: int
    pending: int
    not_applicable: int
    key_gaps: tuple[str, ...]
    basis: tuple[str, ...]


class GapReport(DraftModel):
    report_id: str
    session_id: str
    draft_id: str
    base_revision: int
    input_version: int
    content_hash: str
    context_hash: str | None = None
    kind: Kind
    depth: Depth
    ruleset: VersionRef = RULESET
    traits: tuple[str, ...]
    observations: tuple[Observation, ...]
    gaps: tuple[SpecGap, ...]
    suggestions: tuple[EnrichmentSuggestion, ...]
    questions: tuple[ClarificationQuestion, ...]
    quality: dict[str, QualityDimension]
    readiness: Literal["discussion", "review", "decomposition_preview", "signoff_ready"]
    signed: bool
    engineering_checked: bool = False
    engineering_ruleset: VersionRef | None = None
    paused: bool = False
    progress: Literal["target_reached", "waiting_user", "blocked", "budget_exhausted", "ready", "paused"]
    evaluated: int
    reused: int
    model_calls: int = 0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    model_latency_ms: int | None = None
    semantic_status: Literal["disabled", "complete", "failed", "budget_exhausted", "unavailable"] = "disabled"
    semantic_error: str | None = None
    semantic_reused: int = 0
    semantic_total: int | None = None
    stale: bool = False
    created_at: str


def incomplete_semantic_check(report: GapReport) -> bool:
    """A requested semantic pass cannot be downgraded to a rule-only success."""
    return report.semantic_status not in {"disabled", "complete"}


def current_engineering_check(report: GapReport) -> bool:
    return report.engineering_checked and report.engineering_ruleset == ENGINEERING_RULESET


def rule(key, dimension, kinds, condition, depth, severity, gap_type, description, action,
         roles=("product",), method="deterministic"):
    return GapRule(rule_id=key, category=dimension, applicable_object_types=kinds,
                   applicability_condition=condition, target_depth=depth, severity=severity,
                   gap_type=gap_type, description=description, remediation_guidance=action,
                   capabilities=roles, detection_method=method)


VAGUE = re.compile(r"尽快|适当|便捷|快速(?!再?(?:连续|点击|输入|切换))|流畅|体验良好|高效|足够|友好|及时|易用|性能良好|as needed|user.friendly|and so on|fast enough", re.I)
EXCEPTION = re.compile(r"失败|异常|取消|重试|重复|冲突|超时|断开|无效|拒绝|库存不足|error|fail|retry|reject|conflict|invalid", re.I)
_GENERIC_ACCEPTANCE = re.compile(r"^(?:完成目标|满足需求|符合预期|测试通过|功能正常|正常运行)\s*[:：。\s]", re.I)
_UI_INVENTORY = re.compile(r"(?:页面|界面)中?(?:仅|只)?提供[^。；，]{0,40}(?:输入框|文本框|按钮|复选框|下拉框)$")
_COUNTED_CONTROL = re.compile(
    r"^(?:(?:界面|页面|窗口)中?)?不(?:新增|增加|出现)(?:状态栏|图标|输入框|文本框|按钮|复选框|下拉框)(?=$|[、和或，,])|"
    r"(?:页面|界面|窗口)(?:加载后|打开后|中|上)?[，,\s]*(?:仅|只)?(?:渲染|包含|有|提供)"
    r"\s*(?:[零一二两三四五六七八九十百]+|\d+)\s*个?\s*(?:多行|单行)?"
    r"(?:输入框|文本框|按钮|复选框|下拉框|<?(?:textarea|button|select|input)\b>?)", re.I)
_FILE_OUTCOME = re.compile(
    r"(?:离线|断网|无网络)(?:环境)?(?:下|时|后)?[，,\s]*(?:双击|打开)"
    r"(?:\s*(?:[\w.-]+\.\w+|文件))?\s*(?:后)?(?:仍|也)?(?:可|可以|能够|能)(?:直接|本地)?(?:打开|运行|启动)|"
    r"(?:代码|脚本|样式|资源)(?:均|都)?(?:位于|内联于|包含在|整合在)同一(?:个|份)?\s*[\w.-]+\.\w+", re.I)
# Zero is a measurable outcome even when written as an empty state or
# absence of a request. Require an observation target, not just an action.
_ZERO_OUTCOME = re.compile(
    r"(?:初始(?:状态|时)?)?(?:多行|单行)?(?:文本框|输入框|列表|结果区|结果|表格|记录集)"
    r"(?:中|内)?(?:的)?(?:内容|值|数据)?(?:应|仍|必须)?"
    r"(?:(?:为|是|保持为?)空(?:白|字符串|列表)?|(?:无|没有|不含)(?:任何)?(?:字符|(?:预设)?内容|条目|记录)"
    r"(?:（(?:含|包括)[^（）？?。]{1,24}）)?)$|"
    r"(?:(?:浏览器|开发者工具)(?:的)?)?(?:网络面板|网络日志|请求日志|Network\s*面板)(?:中|内|上)?"
    r"(?:应|必须)?(?:无|没有|未出现|未记录|不存在|未发起|未产生|显示\s*0\s*(?:条|个|次)?)"
    r"(?:任何)?(?:外部|外网|网络|跨域|远程|HTTP[S]?)?(?:资源)?请求(?:记录)?$", re.I)
_STORED_OUTCOME = re.compile(
    r"(?:内容|记录|数据|文本|文件)(?:已|已经|成功)(?:存入|保存至|保存到|写至)(?:本地存储|数据库|文件|磁盘|缓存)$")

# A failed mutation has a testable outcome when the affected record is
# named and the criterion asserts that its prior state survives.
_REJECTED_CHANGE = re.compile(
    r"[\w-]{0,12}(?:取消|删除|修改|更新|撤销)(?:[\w-]{0,24}请求)?失败(?:且|并且?|[，,])"
    r"(?:不改变|不修改|不更新)(?:原有|已有|原|该)?(?:预约|订单|申请|条目|记录)(?:记录|状态)?$")


def _measured_state(line):
    # Vary the setup and actor independently of the result. Require a full
    # assertion on a named target. Do not pick a state out of a conditional.
    if re.search(r"检查|询问|如果|假设|若|确认是否|有无|能否|期待|期望|查看是否|不确定|[?？]", line):
        return False
    if _REJECTED_CHANGE.fullmatch(line) and not re.search(
            r"不|未必|也许|或许|可能|能否|或|并非|尝试|确认|假如|只要", line.partition("失败")[0]):
        return True
    outcome = re.split(r"[，,；;]|(?:时|后)(?=(?:多行|单行)?(?:输入框|文本框|列表|结果区|表格|网络面板))", line)[-1]
    return bool(_ZERO_OUTCOME.fullmatch(outcome) or _STORED_OUTCOME.fullmatch(outcome.rsplit("且", 1)[-1]))


_OFFLINE_START = re.compile(
    r"(?:离线|断网|无网络)(?:环境)?(?:下|时|后)?[，,\s]*(?:直接)?(?:双击|打开)"
    r"\s*(?:[\w.-]+\.\w+|(?:该|此)?文件)\s*(?:后)?(?:仍|也)?(?:可以|可|能够|能)(?:正常|直接)?"
    r"(?:打开|启动|运行|(?:显示|展示|进入)(?:应用|操作|主|初始|登录)?(?:界面|页面))$", re.I)
# A bounded listing and a quantified concurrency invariant both have
# reproducible outcomes. Generic listing/success descriptions do not.
_LISTED_SET = re.compile(
    r"(?:页面|界面|列表|表格)(?:中|上)?(?:正确|完整)?列出[^，。；？?]{0,28}?(?:所有|全部|每个|每条)"
    r"(?!内容|信息|数据|结果|功能|需求|项目|详情|字段|项$)[\w-]{2,30}$")
_PERSISTED = re.compile(
    r"(?:服务|系统|应用|服务器|设备)?(?:重启|重新启动|重新打开|刷新)后[，,]?"
    r"(?![^。；;]*(?:如果|未必|或许|能否|也许|假如|只要|不再|不应|怀疑|若|反之))"
    r"(?:已(?:成功|保存|提交|创建|完成)(?:提交|保存|创建)?的?[\w-]{1,20}|[\w-]{0,20}(?:数据|记录|内容|条目|文件))"
    r"(?:仍然?|依然)(?:在|存在|可见|可用|可查|可被?查询)"
    r"(?:(?:并且?|且|同时)(?:仍然?)?可(?:以)?(?:被)?(?:查询|查到|读取|检索|访问|查看))?$")
_RETAINED_SET = re.compile(
    r"(?:服务|系统|应用|服务器|设备)?(?:重启|重新启动|重新打开|刷新)后[，,]?"
    r"(?:[A-Za-z][A-Za-z0-9_.-]{0,31} *)?(?:(?:数据库|文件|存储)中)?"
    r"(?:已有|原有|此前保存|已保存|已提交|已成功提交|已成功)的?"
    r"(?![^。；;]*(?:如果|未必|或许|能否|也许|假如|只要|不再|不应|怀疑|若|反之|检查|应当|尝试|没有|不完整))"
    r"[\w-]{0,20}(?:数据|记录|内容|条目|文件)(?:(?:均|仍|全部)?完整保留|"
    r"(?:仍然?|依然)存在(?:且|并且?)未被?丢失)$")

_CONCURRENT_WINNERS = re.compile(
    r"(?:两人|多人|双方|(?:[两二三四五六七八九十百]+|[2-9]|[1-9]\d+)(?:个)?(?:人|用户|请求|客户端))"
    r"(?:同时|并发)[^。；？?]{1,36}?(?:(?:只有|仅有|仅|恰有|恰好)(?:一|1)(?:名用户|人|个请求|个客户端)"
    r"(?:[\u4e00-\u9fff]{1,6})?成功|(?:只|仅)(?:生成|产生|创建)(?:一|1)(?:条|个|份)[\w-]{2,16}"
    r"[，,](?:另一人|其他人|其余请求)(?:收到|得到)[^。；？?]{1,20}提示)$")
# A validation test has a measurable binary outcome when the input is a
# literal, not a placeholder such as "valid data". Keep spaces inside quotes.
_LITERAL = r"""(?:'[^'\n]{0,70}'|"[^"\n]{0,70}"|“[^”\n]{0,70}”|‘[^’\n]{0,70}’|[-+]?[0-9]+(?:\.[0-9]+)?)"""
_VALIDATION_OUTCOME = re.compile(
    rf"输入 *{_LITERAL}(?: *、 *{_LITERAL})* *(?:时)?(?:均|应)?"
    r"(?:通过校验|校验(?:通过|失败)|(?:判定|判|视)为(?:有效|无效|合法|非法))$")

_RESULT = re.compile(
    r"按\s*[\w.]+\s*(?:升序|降序)(?:排列|排序|展示)?|"
    r"响应(?:统一)?为\s*\{\s*\"[^\"]+\"\s*:|"
    r"(?:重启|重新启动|重新打开)后[^。；]{1,80}(?:与|和)(?:重启|重新启动|关闭)前(?:完全)?(?:一致|相同)|"
    r"(?:库存|状态|余额|记录|数量|总量)(?:保持)?不变|"
    r"(?:增加|减少|递增|递减|加上|减去)\s*[-+]?\d|"
    r"(?:标记|标注|设置|更新)为(?:已|未)[\u4e00-\u9fff]{1,8}|"
    r"(?:数据|内容|记录|修改|条目)(?:仍然|仍)?(?:不丢失|不会丢失|不丢弃|不消失)|"
    r"(?:回到|归为|重置为|看到)\s*(?:初始)?(?:数字|数值|值)?\s*[-+]?\d|"
    r"(?:抛出|\braises?\s+)\s*[`\"]?[a-z_][\w.]*(?:Error|Exception)(?![a-zA-Z0-9_])|"
    r"(?:离线|断网|无网络|本地)(?:环境)?(?:下)?(?:仍|也)?(?:可|能)(?:直接|本地)?(?:打开|运行|启动|读取)|"
    r"(?:仅|只)(?:有|包含|交付|生成|输出|保留|产生)\s*(?:[一二两三四五六七八九十]+|\d+)\s*"
    r"(?:个|份|条|行|张|封)?\s*(?:文件|记录|消息|报表|附件|通知|[`“\"]?[\w.-]+\.\w+)|"
    r"(?:不引用|不调用|不写入|不包含|不发起)[^，。；\s]{2,}|"
    r"(?:输出|结果)[^，。；]{0,16}覆盖\s*\d+\s*[-–~至]\s*\d+|"
    r"(?:显示|展示|提示|返回|拒绝|阻止|拦截|保留|保持|变为|恢复|进入|可见|可查看|不可见|隐藏|清空|不可访问|"
    r"(?:逐次|依次|每次)(?:累加|递增|递减|增加|减少)|保存(?:在|到|至|成功)|写入|存储(?:在|于)|被(?:删除|创建|更新|拒绝)|(?:禁止|不得|不会|不再|无法|不允许)\S+|"
    r"(?:页面|界面|列表|结果)中?包含|(?:为|等于|达到|不超过|至少|低于|高于|[<>=≤≥])\s*\d|"
    r"\b(?:rejects?|displays?|returns?|shows?|remains?|must not|prevents?|is saved|is denied)\b)", re.I)
_ACTION_ONLY = re.compile(r"(?:点击|按下|选择|单击|双击|click|press)\s*[^，,。；;后时为]{0,30}$", re.I)


def engineering_acceptance(line):
    """A concrete outcome, measured property or observable invariant supplies the test oracle."""
    line = line.strip().rstrip("。.!！")
    if not line or line.endswith(("?", "？")) or VAGUE.search(line) or _GENERIC_ACCEPTANCE.match(line + " "):
        return False
    if (_UI_INVENTORY.fullmatch(line) or _COUNTED_CONTROL.search(line) or _FILE_OUTCOME.search(line)
            or (not re.search("是否|可能|不确定|希望|不一定|建议", line)
                and (_LISTED_SET.fullmatch(line) or _CONCURRENT_WINNERS.fullmatch(line) or _PERSISTED.fullmatch(line)
                     or _RETAINED_SET.fullmatch(line) or _VALIDATION_OUTCOME.fullmatch(line)
                     or _measured_state(line) or _OFFLINE_START.fullmatch(line)))):
        return True
    if _ACTION_ONLY.search(line) and not re.search(r"后|时|，|,|逐次|依次|每次|\bthen\b", line, re.I):
        # "点击显示按钮" is an action; "输入 0 点击显示 32" contains
        # an explicit post-action result even when the connective is absent.
        return bool(re.search(r"""(?:点击|按下|选择|单击|双击)(?:显示|返回|输出)\s*['"‘“]?[-+]?\d""", line)
                    and not line.endswith(("按钮", "按键", "控件", "选项")))
    for match in _RESULT.finditer(line):
        after = line[match.end():].strip()
        if match[0] in {"返回", "显示", "展示", "提示", "进入", "写入", "变为", "阻止", "保留", "保持"} and not after:
            continue
        if re.fullmatch(r"(?:正常|良好|正确|符合预期|正常结果|正确结果)", after):
            continue
        return True
    return False


def linked_working_draft(session, draft):
    return working_base(session, draft)


def _engineering_checks(session, draft, raw, reqs, present, check=None):
    linked = linked_working_draft(session, draft)
    working = linked.content["content"] if linked else {}
    delivery = raw.get("delivery_requirements", ())
    constraints = (*raw.get("technical_constraints", ()), *raw.get("development_constraints", ()))
    platform_lines = [line for line in delivery if re.match(r"^(?:目标|运行)平台\s*[:：]", line)]
    artifact_lines = [line for line in delivery if re.match(r"^交付形式\s*[:：]", line)]
    text = " ".join(positive_delivery_clauses((*delivery, *constraints)))
    platform_text = " ".join(positive_delivery_clauses(platform_lines)) if platform_lines else text
    platforms = {kind for kind, pattern in PLATFORMS.items() if re.search(pattern, platform_text, re.I)}
    artifacts = {kind for kind, pattern in ARTIFACTS.items() if re.search(pattern, text, re.I)}
    # Match the deliverable itself, allowing modifiers but not a screenshot
    # or document about a web page. The shared filter excludes proposals.
    if explicit_web_delivery(delivery):
        artifacts.add("web")

    def labelled(lines):
        return any(re.split("[:：]", line, maxsplit=1)[1].strip() for line in positive_delivery_clauses(lines) if re.search("[:：]", line))

    def verify(key, dimension, kind, condition, severity, title, action, *, value, target=(), evidence=(),
               active=True, scope="@draft", details="", gap_type="HANDOFF_GAP"):
        config = rule(f"engineering.{key}", dimension, (kind,), condition, "handoff_ready",
                      severity, gap_type, title, action, ("architect",) if dimension != "acceptance" else ("product",))
        if key == "acceptance":
            if check:
                check(config, scope, value, lambda: "pass" if any(map(engineering_acceptance, value)) else "fail",
                      active=active, targets=target, evidence=evidence, details=details)
                return
            value = any(map(engineering_acceptance, value))
        present(config, scope, value, active=active, targets=target, evidence=evidence, details=details)

    verify("platform", "handoff", "section", "正式软件交接", "blocking", "目标运行平台待确认",
           "在交付要求中记录已确认的平台。", value=bool(platforms) or labelled(platform_lines),
           target=("delivery_requirements",), evidence=draft.source_seqs, gap_type="AMBIGUOUS")
    verify("artifact", "handoff", "section", "正式软件交接", "blocking", "软件交付形式待确认",
           "在交付要求中写明可验收的制品形式。", value=bool(artifacts) or labelled(artifact_lines),
           target=("delivery_requirements",), evidence=draft.source_seqs, gap_type="AMBIGUOUS")
    constraint_platforms = {kind for kind in {"windows", "android", "ios", "macos", "linux"}
                            if any(re.search(PLATFORMS[kind], line, re.I)
                                   and re.search(r"仅限|只支持|\b(?:only|exclusive)\b", line, re.I)
                                   for line in positive_delivery_clauses(constraints))}
    verify("compatibility", "handoff", "section", "平台和制品明确或存在平台独占约束", "blocking",
           "交付形式或独占运行约束与目标平台冲突", "确认可在目标平台运行的制品和约束。",
           value=(not artifacts - platforms and not constraint_platforms - platforms),
           active=bool(platforms and (artifacts or constraint_platforms)), target=("delivery_requirements",),
           evidence=draft.source_seqs,
           details=" / ".join((*platform_lines, *artifact_lines, *sorted(constraint_platforms))), gap_type="CONFLICT")
    network = global_network_clauses(constraints)
    offline = [line for line in network if re.search(r"^运行环境\s*[:：]\s*离线|必须离线|无需联网|断网可用", line)]
    online = [line for line in network if re.search(r"必须联网|需要始终联网|仅在线运行", line)]
    verify("network_conflict", "constraints", "constraint", "同版明确要求离线和持续联网", "blocking",
           "离线运行与持续联网约束冲突", "确认核心功能断网时的行为及真正需要联网的功能。",
           value=not (offline and online), active=bool(offline or online), target=("technical_constraints",),
           evidence=draft.source_seqs, details=" / ".join((*offline, *online)))
    verify("scope", "requirements", "draft", "正式软件交接", "blocking", "缺少首版目标或可实施范围",
           "保留首版目标和至少一项必需需求。", value=bool(raw.get("goals") and any(req.priority == "must" for req in reqs.values())),
           target=("requirements",), evidence=draft.source_seqs)
    for key, req in reqs.items():
        verify("acceptance", "acceptance", "requirement", "必需需求", "blocking", "必需需求缺少可观察验收",
               "给出触发操作和实际可观察的预期结果。", value=req.acceptance_criteria,
               active=req.priority == "must", scope=key, target=(key,), evidence=req.source_seqs,
               details=req.text[:160], gap_type="UNTESTABLE")
    verify("runtime", "constraints", "section", "已选择平台", "important", "运行环境约束尚待补充",
           "根据实际交付补充运行环境；可由实施阶段选定的细节留给任务规划。",
           active=bool(platforms), value=any(re.search(r"运行环境|离线|联网|版本|runtime|offline", line, re.I)
                                           for line in constraints),
           target=("technical_constraints",), evidence=draft.source_seqs)
    modules = working.get("modules", ())
    verify("module_responsibility", "relations", "draft", "关联草稿中存在模块", "important", "核心模块职责尚待描述",
           "为已有模块补充职责；简单项目可保留单模块。", active=bool(modules),
           value=all(item.get("text") and item["text"] != item.get("name") for item in modules))
    verify("integration", "relations", "draft", "关联草稿有多个模块", "important", "模块间关键交接尚待核对",
           "补充实际存在的依赖、关键数据流或集成风险。", active=len(modules) > 1,
           value=any(item.get("depends_on") for item in modules) or bool(working.get("business_flows")))
    for item in working.get("external_dependencies", ()):
        verify("dependency", "risks", "external_dependency", "已记录外部依赖", "important", "外部依赖仍待核对",
               "在规划阶段确认接口、失败处理和替代方案。", value=item.get("status") == "confirmed",
               scope=item["id"], evidence=item.get("source_seqs", ()), details=item["text"][:160])
    for item in working.get("assumptions", ()):
        if not re.search(r"运行|集成|依赖|平台|构建|权限|交付", item["text"]):
            continue
        verify("assumption", "risks", "assumption", "涉及交付的暂定假设", "important", "交付假设仍需验证",
               "记录验证条件；仅经证据确认的重大阻断应登记为正式问题。", value=False,
               scope=item["id"], evidence=item.get("source_seqs", ()), details=item["text"][:160])
    verify("decision_trace", "traceability", "draft", "有方案评分或交付记录", "important", "关键选择缺少来源",
           "保留用户确认、方案比较或设计决策的有效引用。", active=bool(delivery or draft.scorecard_id),
           value=bool(set(draft.source_seqs) & {message.seq for message in session.messages}), evidence=draft.source_seqs)
TRAITS = {
    "multiuser": r"多人|多用户|角色|管理员|买家|卖家|商家|社区|会员|multi.user|admin|buyer|seller",
    "trade": r"交易|支付|退款|下单|商品购买|购买商品|checkout|payment|refund",
    "realtime": r"实时协作|共同编辑|同步编辑|共享编辑|在线协作|real.time collaborat|co.edit",
    "personal": r"个人|本地|离线|单人|personal|offline|single.user",
}


def assess(session, draft, *, kind, depth, previous, report_id, created_at, signed=False,
           max_questions=3, deferred=(), answered=(), paused=False, semantic=(), semantic_usage=None,
           context_hash=None, index=None):
    revision = draft_revision(draft)
    digest = content_hash(draft.content)
    index = index or build_index(session, draft, revision)
    working = draft.working_schema_version == 2
    raw = draft.content.get("content", {}) if working else draft.content
    objects = index.objects
    corpus = " ".join(f"{obj.title} {obj.description}" for obj in objects.values()
                      if obj.kind in {"product_name", "goal", "positioning", "module", "flow", "actor", "requirement"})
    traits = tuple(name for name, pattern in TRAITS.items() if re.search(pattern, corpus, re.I))
    superseded = {message.replaces_answer_seq for message in session.messages}
    known = {message.seq for message in session.messages} - superseded
    previous_observations = {(item.rule.rule_id, item.scope): item for item in previous.observations} if previous else {}
    observations = []
    reused = 0

    def check(config, scope, inputs, evaluate, *, active=True, targets=(), evidence=(), details=""):
        nonlocal reused
        targets = tuple(key for key in targets if key in objects)
        evidence = tuple(sorted(known & set(evidence)))
        applicable = active and DEPTHS.index(depth) >= DEPTHS.index(config.target_depth)
        fingerprint = content_hash([RULESET.version, config.model_dump(mode="json"), inputs, applicable, targets, evidence, details])
        saved = previous_observations.get((config.rule_id, scope))
        if (saved and saved.fingerprint == fingerprint
                and (not config.rule_id.startswith("engineering.") or current_engineering_check(previous))):
            reused += 1
            observations.append(saved)
            return
        outcome = evaluate() if applicable else "not_applicable"
        observations.append(Observation(rule=config, scope=scope, fingerprint=fingerprint, outcome=outcome,
                                        targets=targets, evidence=evidence, details=details))

    def present(config, scope, value, **kwargs):
        check(config, scope, value, lambda: "pass" if value else "fail", **kwargs)

    if working:
        dimensions = {"product_name": "goals", "positioning": "goals", "goals": "goals",
                      "actors": "requirements", "modules": "requirements", "business_flows": "flows",
                      "scenarios": "scenarios", "scope_in": "constraints", "boundaries": "constraints"}
        minimal_outline = (depth == "outline"
                           and draft.content.get("template_ref") == MINIMAL_SOFTWARE_TEMPLATE.ref.model_dump())
        template = MINIMAL_SOFTWARE_TEMPLATE if minimal_outline else DEFAULT_SOFTWARE_TEMPLATE
        for field in template.fields:
            if not field.required or field.id not in dimensions:
                continue
            config = rule(f"template.{field.id}", dimensions[field.id], ("working_draft",), "模板必填字段",
                          DEPTHS[field.level - 1], "blocking", "MISSING", f"缺少{field.title}", field.description)
            present(config, "@draft", raw.get(field.id))
        trusted = tuple(sorted(message.seq for message in session.messages
                               if message.seq in known and message.role.value == "user"))
        context = EvidenceContext(session_id=session.session_id, input_version=draft.input_version,
                                  visible_source_seqs=tuple(sorted(known)), confirmed_source_seqs=trusted)
        structural = InitialDraftQualityGate().evaluate(draft.content, context)
        for finding in structural.findings:
            if finding.rule_id in {"template.required", "policy.required_view"}:
                continue
            if finding.rule_id.startswith(("evidence.", "constraint.")):
                category = "traceability" if finding.rule_id.startswith("evidence.") else "constraints"
                item = rule(f"publication.{finding.rule_id}", category, ("working_draft",),
                            "现有草稿质量门禁", "outline",
                            "blocking" if finding.blocks_publication else "important",
                            "UNTRACED" if category == "traceability" else "CONFLICT",
                            finding.message, finding.suggestion)
                present(item, finding.path, False)
            if "cycle" in finding.rule_id:
                item = rule(f"publication.{finding.rule_id}", "relations", ("working_draft",),
                            "现有草稿质量门禁", "outline", "blocking", "INVALID_REFERENCE",
                            finding.message, finding.suggestion, ("architect",))
                present(item, finding.path, False)
    else:
        for field, dimension, title in (("product_name", "goals", "产品名称"), ("goals", "goals", "项目目标"),
                                        ("target_users", "requirements", "目标用户"),
                                        ("requirements", "requirements", "核心需求"),
                                        ("in_scope", "constraints", "项目范围")):
            config = rule(f"candidate.{field}", dimension, ("candidate",), "候选规格",
                          "structured", "blocking", "MISSING", f"缺少{title}", f"明确{title}并引用已确认依据。")
            if field == "in_scope":
                linked = linked_working_draft(session, draft)
                value = raw.get("scope") or raw.get("in_scope")
                if linked and not value:
                    value = linked.content.get("content", {}).get("scope_in")
                check(config, "@draft", value, lambda: "pass" if value else "pending")
            else:
                present(config, "@draft", raw.get(field))

    primary = {"module", "flow", "requirement", "nonfunctional_requirement"}
    evidence_rule = rule("evidence", "traceability", tuple(sorted(primary)), "主要设计对象",
                         "structured", "important", "UNTRACED", "缺少有效来源",
                         "引用明确支持该条目的会话消息。")
    vague_rule = rule("ambiguity", "requirements", tuple(sorted(primary)), "主要设计对象",
                      "structured", "important", "AMBIGUOUS", "用词缺少可验证的具体含义",
                      "明确触发条件及用户可以观察到的结果。")
    reqs = {item.requirement_id: item for item in DraftSpec.parse(raw).requirements} if not working else {}
    engineering_checked = not working and depth == "handoff_ready"
    for obj in objects.values():
        if obj.kind not in primary:
            continue
        key = obj.object_id
        value = obj.description or obj.title
        present(evidence_rule, key, bool(obj.source_seqs) and set(obj.source_seqs) <= known,
                targets=(key,), evidence=obj.source_seqs, details=obj.title)
        match = VAGUE.search(value)
        present(vague_rule, key, not bool(match), targets=(key,), evidence=obj.source_seqs,
                details=f"{obj.title}（{match[0]}）" if match else "")
        if key in reqs and not (engineering_checked and reqs[key].priority == "must"):
            criteria = reqs[key].acceptance_criteria
            config = rule("acceptance.observable", "acceptance", ("requirement", "nonfunctional_requirement"),
                          "候选需求", "detailed", "important", "UNTESTABLE", "缺少可观察的验收条件",
                          "给出前置条件、触发操作和可观察结果；指标须由用户确认。", ("product", "reviewer"))
            def acceptance():
                return "pass" if any(engineering_acceptance(line) for line in criteria) else "fail"
            check(config, key, [obj.kind, criteria], acceptance, targets=(key,), evidence=obj.source_seqs,
                  details=obj.title)

    if engineering_checked:
        _engineering_checks(session, draft, raw, reqs, present, check)

    invalid_relations = index.invalid_relations
    for relation in invalid_relations:
        config = rule("relations.invalid", "relations", ("draft",), "基线结构化引用",
                      "outline", "blocking", "INVALID_REFERENCE", "存在失效引用",
                      "核对关系两端的稳定 ID、类型及归属。", ("architect",))
        present(config, relation, False, details=relation)
    if not invalid_relations:
        config = rule("relations.invalid", "relations", ("draft",), "基线结构化引用",
                      "outline", "blocking", "INVALID_REFERENCE", "存在失效引用",
                      "核对关系两端的稳定 ID、类型及归属。", ("architect",))
        present(config, "@draft", True)

    if working:
        def normalized(section):
            return {re.sub(r"[\W_]+", "", item["text"]).casefold(): item for item in raw.get(section, ())}
        within, excluded = normalized("scope_in"), normalized("scope_out")
        conflicts = sorted((within.keys() & excluded.keys()) - {""})
        config = rule("scope.overlap", "constraints", ("scope",), "首版范围内外存在完全相同的条目",
                      "structured", "blocking", "CONFLICT", "同一条目同时列入范围内和范围外",
                      "确认该能力是否在首版范围内。")
        if not conflicts:
            present(config, "@draft", True)
        for key in conflicts:
            pair = (within[key], excluded[key])
            present(config, pair[0]["id"], False, targets=tuple(item["id"] for item in pair),
                    evidence=tuple(seq for item in pair for seq in item.get("source_seqs", ())), details=pair[0]["text"])
        for item in normalized("suggestions").values():
            if item["text"] not in {entry["text"] for entry in excluded.values()}:
                continue
            config = rule("scope.excluded_suggestion", "constraints", ("suggestion",), "建议命中已排除的范围",
                          "structured", "optional", "SCOPE_DRIFT", "建议超出首版范围",
                          "如需调整产品范围，请另行确认范围变更。")
            present(config, item["id"], False, targets=(item["id"],), evidence=item.get("source_seqs", ()),
                    details=item["text"])

    scenarios = [obj for obj in objects.values() if obj.kind in {"flow", "flow_step", "scenario", "requirement"}]
    scenario_text = {}
    for obj in scenarios:
        req = reqs.get(obj.object_id)
        criteria = req.acceptance_criteria if req else ()
        scenario_text[obj.object_id] = " ".join((obj.title, obj.description, *criteria))

    def coverage(key, condition, pattern, message, action, kinds, dimension="scenarios", gap_type="UNCOVERED_SCENARIO"):
        config = rule(key, dimension, kinds, condition, "detailed", "important", gap_type, message,
                      action, ("product", "architect"))
        matching = [key for key, text in scenario_text.items() if re.search(pattern, text, re.I)]
        eligible = [obj for obj in scenarios if obj.kind in {"flow", "requirement"}]
        target = tuple(obj.object_id for obj in eligible) if len(eligible) == 1 else ()
        present(config, "@draft", matching, active=(condition == "存在核心业务行为" and bool(eligible)) or condition in traits,
                targets=target)
    coverage("scenarios.exception", "存在核心业务行为", EXCEPTION.pattern, "未记录核心异常路径",
             "确认核心操作失败、取消或重试后的状态和可观察结果。", ("flow", "requirement"))
    coverage("trade.retry", "trade", r"重复|幂等|重试|duplicate|idempot",
             "缺少交易重复提交规则", "明确重复请求是否复用已有交易以及失败后的恢复方式。", ("flow", "requirement"))
    coverage("multiuser.access", "multiuser", r"权限|归属|仅.*本人|仅.*自己的|permission|owner|access control",
             "缺少操作权限和数据归属", "确认哪个角色可以读取或修改哪些记录。", ("flow", "requirement"),
             "constraints", "UNDERSPECIFIED")
    coverage("realtime.recovery", "realtime", r"重连|断开|冲突|reconnect|conflict",
             "缺少实时同步异常规则", "明确冲突修改和连接恢复时如何处理共享状态。", ("flow", "requirement"))
    coverage("personal.persistence", "personal", r"保存|恢复|持久化|persist|save|(?:无需|不)存储|"
             r"(?:刷新(?:或重新加载)?|重新打开|重新加载)(?:页面)?(?:后)?(?:归零|清空|重置|(?:重新)?显示\s*0(?!\d))",
             "缺少保存和恢复行为", "说明数据在退出、重启或写入失败后如何处理。", ("flow", "requirement"),
             "requirements", "UNDERSPECIFIED")

    for obj in objects.values():
        if obj.kind not in {"risk", "external_dependency", "open_question", "review_finding"}:
            continue
        config = rule("risk.unresolved", "risks", (obj.kind,), "已记录风险、依赖、问题或独立评审发现",
                      "structured", "important", "FEASIBILITY_RISK", "存在待确认的风险或依赖",
                      "复核原记录的责任人、处理方案和关闭条件。", ("product", "architect"))
        present(config, obj.object_id, obj.status in {"confirmed", "closed"}, targets=(obj.object_id,),
                evidence=obj.source_seqs, details=obj.title)

    review = session.review_of(draft.draft_id)
    verdict = getattr(getattr(review, "verdict", None), "value", getattr(review, "verdict", None))
    reviewed = bool(review and review.input_version == draft.input_version and verdict in {"pass", "revise"}
                    and not any(item.severity.value == "blocking" for item in review.findings)
                    and (not draft.patch_metadata or review.reviewed_content_hash == digest))
    open_blockers = [issue.issue_id for issue in session.issues.values()
                     if issue.input_version == draft.input_version and issue.status.value != "closed"
                     and (getattr(issue, "blocking", False) or getattr(getattr(issue, "severity", None), "value", None) == "blocking")]
    delivery = None if working or kind != "candidate" else build_report(
        DraftSpec.parse(raw), session=session, parent=parent_draft(session.drafts, draft))
    gate = rule("handoff.contract", "handoff", ("candidate",), "交付就绪目标", "handoff_ready",
                "blocking", "HANDOFF_GAP", "交付契约存在阻断项", "查看既有交付校验并完成候选规格。", ("reviewer",))
    check(gate, "@draft", delivery.as_dict() if delivery else None,
          lambda: "pending" if delivery is None else "pass" if delivery.ok else "fail",
          details="；".join(item.message for item in delivery.errors[:6]) if delivery else "")
    gate = rule("handoff.review", "handoff", ("candidate",), "交付就绪目标", "handoff_ready",
                "blocking", "HANDOFF_GAP", "缺少通过的独立评审", "对当前候选版本完成独立评审。", ("reviewer",))
    check(gate, "@draft", reviewed, lambda: "pass" if reviewed else "pending")
    gate = rule("handoff.issues", "handoff", ("draft",), "交付就绪目标", "handoff_ready",
                "blocking", "HANDOFF_GAP", "存在未解决的阻断问题", "处理当前输入版本中的正式阻断问题。", ("reviewer",))
    present(gate, "@draft", not open_blockers, details="、".join(open_blockers))
    observations.extend(semantic)

    old_gaps = {item.gap_id: item for item in previous.gaps} if previous else {}
    checks = {change_identity(session.session_id, f"gap:{kind}:{item.rule.rule_id}", item.scope): item
              for item in observations}
    gaps = []
    for gap_id, item in checks.items():
        if item.outcome != "fail":
            continue
        config = item.rule
        if (config.detection_method == "semantic" and semantic_usage and semantic_usage.get("semantic_reused")
                and gap_id in old_gaps and old_gaps[gap_id].status == "closed"):
            continue
        prior = old_gaps.pop(gap_id, None)
        status = "deferred" if gap_id in deferred else (
            "reopened" if prior and prior.status in {"closed", "reopened"} else "open")
        gaps.append(SpecGap(gap_id=gap_id, session_id=session.session_id, draft_id=draft.draft_id,
                            base_revision=revision, content_hash=digest, rule_id=config.rule_id,
                            gap_type=config.gap_type, severity=config.severity, target_object_refs=item.targets,
                            confidence="medium" if config.detection_method == "semantic" else "high",
                            description=f"{config.description} · {item.details}" if item.details else config.description,
                            evidence_refs=item.evidence, impact=config.category,
                            recommended_action=config.remediation_guidance, responsible_capabilities=config.capabilities,
                            resolution_criteria=config.remediation_guidance, status=status))
    for gap_id, prior in old_gaps.items():
        checked = checks.get(gap_id)
        resolved = checked and checked.outcome == "pass"
        if prior.rule_id.startswith("semantic.") and semantic_usage and semantic_usage.get("semantic_status") == "complete":
            inspected = {key for item in semantic if item.scope == "@semantic" and item.outcome == "pass"
                         for key in item.targets}
            resolved = bool(prior.target_object_refs and prior.target_object_refs[0] in inspected)
        if prior.rule_id in {"scope.overlap", "scope.excluded_suggestion"} and working:
            resolved = DEPTHS.index(depth) >= DEPTHS.index("structured") and not checked
        if prior.rule_id == "relations.invalid":
            resolved = any(item.rule.rule_id == prior.rule_id for item in observations) and not any(
                item.rule.rule_id == prior.rule_id and item.details == prior.description.split(" · ")[-1]
                and item.outcome == "fail" for item in observations)
        if prior.rule_id == "risk.unresolved" and prior.target_object_refs:
            resolved = resolved or prior.target_object_refs[0] not in objects
        status = "closed" if resolved or prior.status == "closed" else "stale"
        # Skipping or failing a check cannot clear a conflict on unchanged content.
        if (prior.rule_id == "semantic.conflict" and prior.severity == "blocking"
                and prior.content_hash == digest and prior.draft_id == draft.draft_id
                and status == "stale" and prior.status in {"open", "reopened", "deferred"}):
            status = prior.status
        gaps.append(prior.model_copy(update={"status": status}))
    gaps.sort(key=lambda item: (("blocking", "important", "optional").index(item.severity), item.rule_id, item.gap_id))
    suggestions = []
    questions = []
    active = [gap for gap in gaps if gap.status in {"open", "deferred", "reopened"}]
    for gap in active:
        editable = tuple(key for key in gap.target_object_refs if key not in index.read_only and not objects[key].protected
                         and (objects[key].kind in primary or gap.rule_id.startswith("engineering.")
                              and key == "delivery_requirements"))
        question = gap.gap_type in {"AMBIGUOUS", "CONFLICT"} or (
            gap.gap_type == "UNTESTABLE" and (gap.rule_id.startswith("engineering.") or any(
                key in reqs and (reqs[key].kind == "nonfunctional" or VAGUE.search(reqs[key].text))
                for key in gap.target_object_refs)))
        priority = ("OUT_OF_SCOPE" if gap.gap_type == "SCOPE_DRIFT" else "NEEDS_USER" if question else
                    "REQUIRED" if gap.severity == "blocking" else "OPTIONAL" if gap.severity == "optional" else "RECOMMENDED")
        suggestions.append(EnrichmentSuggestion(
            suggestion_id=change_identity(session.session_id, "enrichment", gap.gap_id), related_gap_ids=(gap.gap_id,),
            objective=gap.description, target_object_refs=editable, estimated_scope="local" if editable else "review",
            required_roles=gap.responsible_capabilities, expected_improvement=gap.recommended_action, priority=priority))
        if question and gap.gap_id not in answered and gap.status != "deferred":
            label = objects[editable[0]].title[:100] if editable else gap.description[:100]
            questions.append(ClarificationQuestion(question_id=f"gap-{gap.gap_id}",
                              question=f"针对「{label}」，{gap.recommended_action.rstrip('。')}？",
                              category="blocking" if gap.severity == "blocking" else "important",
                              reason=gap.description, source_seqs=gap.evidence_refs))
    policy = DEFAULT_DRAFT_POLICY.model_copy(update={"max_initial_questions": max_questions})
    questions.sort(key=lambda question: (question.category != "blocking", question.question_id))
    plan = policy.clarification_policy().plan(questions)
    quality = {}
    for dimension in DIMENSIONS:
        applicable = [item for item in observations if item.rule.category == dimension]
        outcomes = Counter(item.outcome for item in applicable)
        quality[dimension] = QualityDimension(
            applicable=len(applicable) - outcomes["not_applicable"], passed=outcomes["pass"], failed=outcomes["fail"],
            pending=outcomes["pending"], not_applicable=outcomes["not_applicable"],
            key_gaps=tuple(gap.gap_id for gap in active if gap.impact == dimension),
            basis=tuple(sorted({item.rule.rule_id for item in applicable})))
    blockers = any(gap.severity == "blocking" and not gap.rule_id.startswith("engineering.") for gap in active) or bool(open_blockers)
    pending = any(item.outcome == "pending" for item in observations if item.rule.detection_method != "semantic" and not item.rule.rule_id.startswith("engineering."))
    fields_ready = not any(item.outcome == "fail" and item.rule.rule_id.startswith("candidate.") for item in observations)
    readiness = ("discussion" if delivery is None else "review" if not delivery.ok or blockers or not fields_ready
                 else "signoff_ready" if reviewed and not pending else "decomposition_preview")
    required = any(gap.severity != "optional" and gap.status != "deferred" for gap in active)
    usage = semantic_usage or {}
    reused += usage.get("semantic_reused", 0)
    displayed = (*plan.ask_now, *plan.after_draft)[:max_questions]
    progress = ("blocked" if blockers or any(gap.severity == "blocking" for gap in active)
                else "budget_exhausted" if usage.get("semantic_status") == "budget_exhausted"
                else "paused" if paused else "waiting_user" if displayed else "target_reached"
                if not required and not pending and not any(gap.status == "deferred" for gap in active) else "ready")
    return GapReport(report_id=report_id, session_id=session.session_id, draft_id=draft.draft_id,
                     base_revision=revision, input_version=draft.input_version, content_hash=digest, kind=kind,
                     depth=depth, context_hash=context_hash, traits=traits, observations=tuple(observations), gaps=tuple(gaps),
                     suggestions=tuple(suggestions), questions=displayed, quality=quality,
                     readiness=readiness, signed=signed, engineering_checked=engineering_checked,
                     engineering_ruleset=ENGINEERING_RULESET if engineering_checked else None, paused=paused,
                     progress=progress, evaluated=len(observations) - reused,
                     reused=reused, created_at=created_at, **usage)
