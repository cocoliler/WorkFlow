"""从已签收需求识别 Web/界面项目，并提取前端设计约束。

规划与执行共用同一判断：需求明确要交付网页/界面时，不能只生成后端逻辑或
退回通用 JSON 表单，必须安排独立的 ``frontend.html`` 任务并给出界面验收标准。
"""

from __future__ import annotations

import re

_WEB_TARGET = re.compile(
    r"(?:目标平台|运行平台|交付平台|平台)\s*[:：]?\s*(?:Web|网页|浏览器)|"
    r"可部署\s*(?:的)?\s*(?:Web|网页)\s*应用|"
    r"\bWeb\s*(?:应用|前端|页面|界面|版)|网页应用|浏览器(?:访问|打开|运行|端)|"
    r"HTML\s*(?:页面|前端)|单页(?:应用|网页)",
    re.IGNORECASE,
)
_UI_TERMS = re.compile(
    r"界面|页面|前端|表单|按钮|列表|表格|卡片|导航|菜单|弹窗|对话框|输入框|选择器|控件|"
    r"交互|展示|显示|呈现|用户操作|用户体验|响应式|移动端|桌面端|工作台|看板|仪表盘"
)
_UI_DELIVERY = re.compile(
    r"(?:交付|提供|实现|包含|支持|做成|构建).{0,24}(?:界面|页面|前端|网页|Web\s*(?:应用|界面|页面))|"
    r"(?:界面|页面|前端)(?:设计|布局|交互|视觉)",
    re.IGNORECASE,
)
_OPT_OUT = re.compile(
    r"不另建前端|不另建.{0,8}(?:界面|页面)|不新增(?:其他)?(?:界面|前端|页面)|"
    r"无需(?:前端|页面|界面)|不需要(?:前端|页面|界面)|不提供(?:前端|页面|界面)|"
    r"不做(?:前端|界面|页面)|仅(?:需|提供)?(?:后端|接口|逻辑)|"
    r"用现成的.{0,24}JSON\s*输入框|复用.{0,16}(?:网页壳|通用操作页|JSON\s*输入框)|"
    r"JSON\s*输入框.{0,12}(?:提交|输入)",
    re.IGNORECASE,
)


def _texts(content) -> list[str]:
    def lines(name):
        value = getattr(content, name, None) if not isinstance(content, dict) else content.get(name)
        if isinstance(value, str):
            return [value]
        return [str(item) for item in (value or ()) if isinstance(item, str)]

    values = [*lines("product_name"), *lines("background"), *lines("goals"), *lines("target_users"),
              *lines("delivery_requirements"), *lines("technical_constraints"),
              *lines("development_constraints"), *lines("acceptance_criteria")]
    requirements = getattr(content, "requirements", None) if not isinstance(content, dict) else content.get("requirements")
    for item in requirements or ():
        if isinstance(item, dict):
            values.append(str(item.get("text", "")))
            values.extend(str(line) for line in item.get("acceptance_criteria") or ())
        else:
            values.append(str(getattr(item, "text", "")))
            values.extend(str(line) for line in getattr(item, "acceptance_criteria", ()) or ())
    return [line.strip() for line in values if str(line).strip()]


def ui_design_context(content) -> dict:
    """返回前端设计上下文：required、deliverable、evidence（来自签收原文）。"""
    lines = _texts(content)
    joined = "\n".join(lines)
    evidence = [line[:360] for line in lines if _UI_TERMS.search(line) or _UI_DELIVERY.search(line)]
    if _OPT_OUT.search(joined):
        return {"required": False, "deliverable": None, "reason": "explicit_opt_out", "evidence": evidence[:6]}
    web = bool(_WEB_TARGET.search(joined))
    ui = bool(_UI_TERMS.search(joined)) or bool(_UI_DELIVERY.search(joined))
    required = ui and (web or bool(_UI_DELIVERY.search(joined)))
    return {
        "required": required,
        "deliverable": "frontend.html" if required else None,
        "reason": "ui_requirement" if required else "no_ui_requirement",
        "evidence": evidence[:8],
    }


def frontend_task_issues(proposal, spec_content) -> list[dict]:
    """返回候选计划缺少或误配独立前端任务的诊断。"""
    ui = ui_design_context(spec_content)
    if not ui["required"]:
        return []
    frontend = [task for task in proposal.tasks
                if any((item.target_path or "").casefold() == "frontend.html" for item in task.deliverables)]
    if not frontend:
        return [{
            "code": "FRONTEND_PAGE_MISSING", "path": "/tasks",
            "severity": "warning",
            "message": "签收规格包含界面/前端需求，但候选计划没有独立的 frontend.html 交付物，交付后只能回退为通用 JSON 表单页",
            "task_ids": [], "edges": [],
            "suggestion": "新增一个依赖业务逻辑任务的独立前端任务，唯一产物 target_path=frontend.html，并写明界面布局、控件、状态反馈、响应式与可访问性验收条件",
        }]
    issues = []
    for task in frontend:
        paths = [(item.target_path or "").casefold() for item in task.deliverables]
        if paths != ["frontend.html"]:
            issues.append({
                "code": "FRONTEND_TASK_MIXED", "path": "/tasks",
                "severity": "error",
                "message": f"任务 {task.task_id} 混入了其他产物；frontend.html 必须由独立前端任务单独交付",
                "task_ids": [task.task_id], "edges": [],
                "suggestion": "把其他产物移到业务任务，前端任务只保留 target_path=frontend.html 的单个产物",
            })
    return issues
