"""Budgeted planning for already identified information gaps."""

import re
from collections.abc import Iterable
from typing import Literal

from pydantic import Field

from .contracts import ClarificationQuestion, DraftModel, QuestionCategory, VersionRef

ClarificationMode = Literal["blocking_before_draft", "manual"]

SOURCE_GUIDANCE = (
    "用户已明确由现有系统提供的数据，沿用该边界。仅获取或同步方式未定时，"
    "将问题保留在 content.open_questions，category=deferred，不擅自指定实现。"
    "区分数据由谁提供和用什么接口传输。若只缺接口形式或缓存实现，先写明输入与可见结果，"
    "接口选型可记为 deferred。此规则也适用于 CREATE_OUTLINE 内嵌的问题。"
    "手动刷新时读到最新状态不等于要求定时同步，不主动索要轮询周期。"
    "若用户已明确失败提示和数据保护行为，界面布局、占位内容等可逆细节可留待讨论，不能擅自添加数据操作。"
    "来源不明、授权、时效或业务取舍确实影响主流程时仍须澄清。"
)


def _witnessed_format_choice(text, seq, output, question):
    """Keep a redundant presentation question visible without inventing an answer."""
    from discussion_orchestration.candidate_scope import explicit_input_format

    if (not output.content or len(question.affected_modules) != 1 or question.suggested_options
            or re.search(r"必须确认|需确认后|先确认|待确认|撤销|另行|冲突|权限|删除|[?？]", text)
            or re.search(r"权限|授权|审批|删除|隐私|安全|敏感|冲突|时效", question.reason)):
        return False
    prompt = re.fullmatch(
        r"当用户输入(?:含|包含)空格(?:（如[ '0-9或-]{1,48}）)?时，"
        r"是(?:严格)?判定为(“[^”。]{1,35}”)(?:直接)?清空，还是(?:尝试)?去除空格后校验[?？]", question.question)
    if not prompt or not explicit_input_format({seq: text}):
        return False
    rejection = "清空结果并显示" + prompt[1]
    if rejection not in text or "不去空格" not in text:
        return False
    for module in output.content.modules:
        if module.id != question.affected_modules[0] or seq not in module.source_seqs:
            continue
        criteria = module.acceptance_criteria
        return (any("不去空格" in line for line in (module.text, *criteria))
                and any(re.fullmatch(r"输入(?:含|包含)空格(?:、非整数(?:（如 [0-9.]+）)?)?"
                                     r"(?:、超出范围(?:（如 [0-9]+）)?)?(?:或空值)?时，"
                                     + re.escape(rejection) + "。?", line) for line in criteria))
    return False


def implementation_question(request, output, question: ClarificationQuestion, *, reconsider=False) -> bool:
    """Only classify a first-pass question about a positively identified, supplied object."""
    task = request.initial_task
    if (not request.scribe_contract or not task or task.base_draft or task.previous_questions
            or task.asked_ids or task.evidence.pending_questions or question.category != "blocking"):
        return False
    sources = question.source_seqs or output.source_seqs
    if len(sources) != 1 or set(sources) != set(task.evidence.confirmed_source_seqs):
        return False
    text = next((m.text for m in request.messages if m.seq == sources[0] and m.role == "user"), "")
    if not reconsider and _witnessed_format_choice(text, sources[0], output, question):
        return True
    match = re.fullmatch(
        r"[“「]?(\w{2,48})[”」]?的(?:来源[和与及])?(?:同步|更新|获取|接入)(?:机制|方式)"
        r"(?:是什么|如何实现|如何确定|有哪些)?[?？]?", question.question,
    )
    if reconsider and not match:
        # Compound transport questions are *only* eligible for a second
        # reading, never automatic deferral. A repeated question still pauses.
        prompt = question.question
        if ("刷新" in prompt and "恢复读取" in prompt + question.reason
                and not re.search(r"授权|权限|审批|隐私|敏感|安全|删除|写回|清空存储|冲突", prompt + question.reason)):
            from discussion_orchestration.candidate_scope import specified_reload
            if specified_reload({sources[0]: text}):
                return True
        # Recheck a presentation-only question when both the error message
        # and data boundary were supplied. Never choose a display or mutate data.
        if (re.search(r"读(?:取|回)(?:失败|异常)", prompt)
                and re.search(r"(?:UI|界面|页面|文本框).{0,10}(?:显示|展示|呈现)", prompt, re.I)
                and re.search(r"读(?:取|回)(?:失败|异常)[^。；]{0,16}提示[^。；]{1,40}不覆盖[^。；]{0,10}(?:存储|原值)", text)
                and not re.search(r"权限|隐私|保密|敏感|泄露|认证|授权|审批|写回|删除|清空存储|覆盖存储吗|[?？].*是否",
                                  prompt + question.reason)
                and not re.search(r"权限|隐私|保密|敏感|泄露|必须确认|撤销|改为|[?？]", text)):
            return True
        if (re.search(r"接口|API|文件|视图|缓存", prompt, re.I)
                and re.search(r"如何(?:向(?:本|该|目标)系统)?提供|接入方式|接口形式|获取方式", prompt)
                and not re.search(r"授权|权限|审批|时效|必须|延迟|范围|有效期|隐私|合规|安全|可用性|冲突|未确认|不确定",
                                  prompt + question.reason)
                and not re.search(r"权限|授权|实时|时效|同步|延迟|刷新频率|轮询|撤销|改由|不再|尚未|是否|[?？]", text)):
            providers = list(re.finditer(
                r"(?:^|[。；;，,\n])([\w、]{2,64})由((?:现有|已有|上游|外部|既有)系统)(?:已)?提供(?=[。；;，,\n]|$)", text))
            for supplied in providers:
                names = re.split("[、与和及]", supplied[1])
                described = re.match(supplied[2] + r"提供([\w、]{2,64}?)数据的(?:具体)?接口形式", prompt)
                if described:
                    # Permit a shortened name only for a unique, ordered set of inputs.
                    # Never infer a new data object or select an integration method.
                    terms = re.split("[、与和及]", described[1])
                    if (len(providers) == 1 and len(terms) == len(names)
                            and not re.search(r"可能|如果|待确认|未定|其他来源|来源不明", text)
                            and all(len(term) >= 2 and name.endswith(term)
                                    and sum(other.endswith(term) for other in names) == 1
                                    for term, name in zip(terms, names))):
                        return True
                    continue
                if all(len(name) >= 2 and name in prompt for name in names):
                    return True
                # A transport-only question may identify the provider instead of
                # listing its objects. Do not guess among multiple data sources.
                if (len(providers) == 1 and not re.search(r"可能|如果|待确认|未定|其他来源|来源不明", text)
                        and re.fullmatch(supplied[2] + r"提供数据的(?:具体)?接口形式是什么[?？]"
                                         r"(?:[（(](?:例如|比如)[^?？()（）]{1,90}[)）])?", prompt)):
                    return True
    # Proposed mechanisms (e.g. real-time pull) are not a user-specified freshness guarantee.
    if not match or re.search(r"权限|授权|审批|范围|时效|实时|延迟|隐私|合规|安全|可用性|冲突|未确认|不确定",
                              question.question + question.reason):
        return False
    subject = match[1].rsplit("的", 1)[-1]
    if (len(subject) < 2 or re.search(r"是否|可能|如果|尚未|不再|不能|无法|待确认|不提供|改由|应否|[?？]", text)
            or any(subject in item.text for item in task.evidence.required_constraints)):
        return False
    for clause in re.split(r"[。；;，,\n]", text):
        supplied = re.fullmatch(r"\s*([\w、]{2,64})由(?:现有|已有|上游|外部|既有)系统(?:已)?提供\s*", clause)
        if supplied and subject in re.split("[、与和及]", supplied[1]):
            return True
    return False


def classify_question(*, prevents_safe_outline: bool, affects_important_decision: bool) -> QuestionCategory:
    if prevents_safe_outline:
        return "blocking"
    return "important" if affects_important_decision else "deferred"


class ClarificationPlan(DraftModel):
    ask_now: tuple[ClarificationQuestion, ...]
    waiting_on: tuple[ClarificationQuestion, ...]
    unasked_blocking: tuple[ClarificationQuestion, ...]
    after_draft: tuple[ClarificationQuestion, ...]
    deferred: tuple[ClarificationQuestion, ...]
    publication_blocked: bool
    pause_reason: str | None = None


class ClarificationPolicy(DraftModel):
    ref: VersionRef = VersionRef(id="clarification", version=1)
    max_initial_questions: int = Field(default=3, ge=0, strict=True)
    mode: ClarificationMode = "blocking_before_draft"

    def plan(self, questions: Iterable[ClarificationQuestion], *, asked_ids: Iterable[str] = ()) -> ClarificationPlan:
        pending = tuple(questions)
        if len({question.question_id for question in pending}) != len(pending):
            raise ValueError("clarification question IDs must be unique")
        asked = set(asked_ids)
        blocking = tuple(question for question in pending if question.category == "blocking")
        waiting_on = tuple(question for question in blocking if question.question_id in asked)
        new = tuple(question for question in blocking if question.question_id not in asked)
        remaining = max(0, self.max_initial_questions - len(asked))
        ask_now = new[:remaining] if self.mode == "blocking_before_draft" else ()
        unasked = new[len(ask_now):]
        reason = None
        if blocking:
            if unasked:
                reason = ("仍有阻断问题需要人工确认。" if self.mode == "manual"
                          else "初稿提问额度不足，仍有阻断问题需要补充。")
            else:
                reason = "等待阻断问题的回答。"
        return ClarificationPlan(
            ask_now=ask_now, waiting_on=waiting_on, unasked_blocking=unasked,
            after_draft=tuple(question for question in pending if question.category == "important"),
            deferred=tuple(question for question in pending if question.category == "deferred"),
            publication_blocked=bool(blocking), pause_reason=reason,
        )
