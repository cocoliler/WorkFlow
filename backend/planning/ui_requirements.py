"""从已签收需求识别 Web/界面项目，并提取前端设计与能力要求。

规划与执行共用同一判断：需求明确要交付网页/界面时，不能只生成后端逻辑或
退回通用 JSON 表单，必须安排独立的 ``frontend.html`` 任务并给出界面验收标准。

这里刻意只识别通用的产品界面能力（主题、首页/轮播、搜索筛选、可视化选择、
流程、票据、管理后台、数据看板、移动适配），不绑定任何具体行业；证据来自
签收规格原文，供规划与执行提示词引用。
"""

from __future__ import annotations

import re

_WEB_TARGET = re.compile(
    r"(?:目标平台|运行平台|交付平台|平台)\s*[:：]?\s*(?:Web|网页|浏览器)|"
    r"可部署\s*(?:的)?\s*(?:Web|网页)\s*应用|"
    r"\bWeb\s*(?:应用|前端|页面|界面|版|站点|网站)?|网页应用|网页端|网站|浏览器(?:访问|打开|运行|端)|"
    r"HTML\s*(?:页面|前端)|单页(?:应用|网页)",
    re.IGNORECASE,
)
_UI_TERMS = re.compile(
    r"界面|页面|前端|表单|按钮|列表|表格|卡片|导航|菜单|弹窗|对话框|输入框|选择器|控件|"
    r"首页|主视觉|轮播|搜索|筛选|座位图|电子票|管理后台|看板|仪表盘|"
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
#: 宿主集成/嵌入需求：界面需要作为片段或组件挂载进已有宿主页面，而不是独立页面或独立弹窗。
_HOST_EMBED = re.compile(
    r"嵌入(?:到|进|入)?|挂载(?:到|进|入)?|作为.{0,12}(?:片段|组件|子模块|局部).{0,16}(?:集成|接入|嵌入|复用|提供)?|"
    r"(?:集成|接入|嵌入)(?:到|进|入).{0,16}(?:现有|已有|宿主|主站|后台|原|既有)|"
    r"宿主(?:页面|系统|项目|应用|框架)|现有(?:页面|系统|项目|后台).{0,16}(?:集成|接入|嵌入|挂载|复用)",
    re.IGNORECASE,
)

#: 通用界面能力目录：id -> (中文标签, 触发词正则, 设计要点)。触发词只描述产品能力，与行业无关。
CAPABILITY_SPECS = {
    "theme_styling": (
        "主题与视觉风格",
        r"深色|暗色|浅色主题|主题色|配色|视觉风格|品牌风格|电影主题|影院|海报|暗黑|"
        r"dark\s*(?:theme|mode)|theme|brand(?:ing)?|visual\s*(?:style|design)",
        "用 CSS 变量建立主题令牌与一致视觉语言，按需求呈现深色/浅色或品牌主题；无外部图片时用渐变、"
        "网格和内联 SVG/CSS 图形营造主视觉，保持对比度与可读性。",
    ),
    "landing_hero": (
        "首页与主视觉",
        r"首页|主页|首屏|主视觉|海报|落地页|landing|hero|banner|品牌展示|入口页",
        "用清晰的产品标题、价值说明、主操作按钮和分区内容构成首页/首屏；主操作直接进入核心任务。",
    ),
    "carousel": (
        "横幅轮播",
        r"轮播|横幅|banner|carousel|slideshow|焦点图|自动播放|左右切换|上一张|下一张",
        "提供可访问的轮播：上一张/下一张按钮、圆点指示器、当前项 aria-current、键盘可达、可选自动播放并可暂停，"
        "尊重 prefers-reduced-motion；内容独立于业务数据也能正常工作。",
    ),
    "search_filter": (
        "搜索与筛选",
        r"搜索|筛选|过滤|排序|检索|分类|条件|查询结果|search|filter|sort|facet",
        "提供带标签的搜索框与筛选/排序控件、已选条件回显与清除操作、结果数量提示、无结果空状态；"
        "筛选逻辑可用客户端状态或后端 action，但结果必须可追溯。",
    ),
    "selection_grid": (
        "可视化选择网格",
        r"座位图|选座|座位|排期|场次|时段选择|库存格|可视化选择|网格选择|seat\s*map|seat|slot\s*(?:picker|grid)",
        "用数据驱动的可视化网格/座位图呈现可选单元：明确可选、已选、不可用状态，支持鼠标与键盘操作，"
        "使用 aria-pressed/aria-label 说明单元含义，并提供图例、选择计数与已选摘要；不可用单元不可选中。",
    ),
    "booking_flow": (
        "多步业务流程",
        r"预约|预订|购票|下单|结算|支付|提交订单|确认订单|填写信息|流程|步骤|stepper|checkout|booking",
        "把核心任务组织为可理解的步骤或分区表单，提供字段校验、提交中禁用、成功确认与失败重试，"
        "保留已填内容；每一步的请求字段必须对应后端 action 的真实字段。",
    ),
    "ticket_record": (
        "票据与记录详情",
        r"电子票|取票码|票券|票据|凭证|回执|订单详情|订单记录|收据|二维码|ticket|receipt|voucher|booking\s*detail",
        "以结构化卡片/票据样式展示编号、状态、时间、明细与操作，支持打印或复制关键信息；"
        "状态变化后用新数据重新渲染，不使用原始 JSON 作为最终展示。",
    ),
    "admin_console": (
        "管理后台",
        r"管理后台|后台管理|管理端|运营后台|管理界面|数据管理|审核|配置管理|增删改查|admin|backoffice|crud",
        "提供数据表格或卡片列表、搜索筛选、创建/编辑表单（对话框或抽屉）、删除确认与操作反馈；"
        "变更成功后刷新列表，空数据、加载失败与无权限状态都要明确。",
    ),
    "analytics_dashboard": (
        "数据可视化看板",
        r"看板|仪表盘|图表|统计|可视化|趋势|占比|排行|报表|营收|上座率|dashboard|chart|analytics",
        "用指标卡片和可视化图表呈现真实接口数据；在没有外部图表库时使用内联 SVG/CSS 绘制柱状/折线/环形图，"
        "必须带图例、数值标签和无障碍文本/表格替代。",
    ),
    "mobile_responsive": (
        "移动端适配",
        r"移动端|手机端|移动设备|响应式|自适应|小屏|H5|平板|mobile|responsive",
        "采用移动优先的响应式布局，在窄屏下折叠导航、堆叠面板、表格可横向滚动或转为卡片，触控目标不小于 44px，"
        "禁止页面水平溢出。",
    ),
}
# 保持确定顺序，便于提示词与测试稳定。
_FRONTEND_COMPANION = re.compile(
    r"frontend/(?:[a-z0-9_][a-z0-9_-]{0,40}/)*[a-z0-9_][a-z0-9_-]{0,40}\.(?:css|js|svg)\Z")


def is_frontend_deliverable_path(path):
    """前端任务的合法产物路径：入口页或 frontend/ 下的静态伴随源文件。"""
    value = str(path or "").replace("\\", "/")
    return value == "frontend.html" or bool(_FRONTEND_COMPANION.fullmatch(value))


CAPABILITY_IDS = tuple(CAPABILITY_SPECS)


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


def _capabilities(lines: list[str], ui_required: bool) -> list[dict]:
    if not ui_required:
        return []
    results = []
    for key in CAPABILITY_IDS:
        label, pattern, guidance = CAPABILITY_SPECS[key]
        matcher = re.compile(pattern, re.IGNORECASE)
        evidence = [line[:240] for line in lines if matcher.search(line)]
        if evidence:
            results.append({"id": key, "label": label, "evidence": evidence[:3]})
    return results


def _theme_context(lines: list[str], required: bool):
    """按签收原文选视觉主题：主题词驱动，无主题词时按项目内容确定性分散，避免所有项目同一套配色。"""
    if not required:
        return None
    from backend.execution.frontend_assets import select_theme

    return select_theme("\n".join(lines), "\n".join(lines))


def _host_integration(lines: list[str], ui_required: bool) -> dict:
    """签收原文是否要求嵌入宿主页面/以片段形式集成；无界面需求时不适用。"""
    if not ui_required:
        return {"required": False, "evidence": []}
    evidence = [line[:240] for line in lines if _HOST_EMBED.search(line)]
    return {"required": bool(evidence), "evidence": evidence[:4]}


def ui_design_context(content) -> dict:
    """返回前端设计上下文：required、deliverable、capabilities、evidence、theme（来自签收原文）。"""
    lines = _texts(content)
    joined = "\n".join(lines)
    evidence = [line[:360] for line in lines if _UI_TERMS.search(line) or _UI_DELIVERY.search(line)]
    if _OPT_OUT.search(joined):
        return {"required": False, "deliverable": None, "reason": "explicit_opt_out",
                "evidence": evidence[:6], "capabilities": [], "theme": None,
                "host_integration": {"required": False, "evidence": []}}
    web = bool(_WEB_TARGET.search(joined))
    ui = bool(_UI_TERMS.search(joined)) or bool(_UI_DELIVERY.search(joined))
    required = ui and (web or bool(_UI_DELIVERY.search(joined)))
    return {
        "required": required,
        "deliverable": "frontend.html" if required else None,
        "reason": "ui_requirement" if required else "no_ui_requirement",
        "evidence": evidence[:8],
        "capabilities": _capabilities(lines, required),
        "theme": _theme_context(lines, required),
        "host_integration": _host_integration(lines, required),
    }


def frontend_task_issues(proposal, spec_content) -> list[dict]:
    """返回候选计划缺少、误配独立前端任务或前端未衔接业务任务的诊断。"""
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
            "suggestion": "新增一个依赖业务逻辑任务的独立前端任务，唯一产物 target_path=frontend.html；"
                          "任务描述与验收条件逐条覆盖 ui_design.capabilities，并写明页面布局、导航/视图、"
                          "视觉主题、交互流程、控件标签、状态反馈、响应式与可访问性验收条件",
        }]
    issues = []
    for task in frontend:
        paths = [str(item.target_path or "").replace("\\", "/") for item in task.deliverables]
        if "frontend.html" not in paths or any(not is_frontend_deliverable_path(path) for path in paths):
            issues.append({
                "code": "FRONTEND_TASK_MIXED", "path": "/tasks",
                "severity": "error",
                "message": f"任务 {task.task_id} 混入了非前端产物；前端任务只能交付 frontend.html "
                           "以及可选 frontend/**/*.css|js|svg 伴随源文件",
                "task_ids": [task.task_id], "edges": [],
                "suggestion": "把其他产物移到业务任务；如需拆分样式或脚本，可额外产出 frontend/*.css、frontend/**/*.js、"
                              "frontend/**/*.svg，由宿主内联打包进单页",
            })
        wired = any(
            (item.get("kind") if isinstance(item, dict) else getattr(item, "kind", None)) == "task"
            for item in task.inputs
        )
        if not wired and any(other.task_id != task.task_id for other in proposal.tasks):
            issues.append({
                "code": "FRONTEND_TASK_UNWIRED", "path": "/tasks",
                "severity": "warning",
                "message": f"前端任务 {task.task_id} 没有通过 inputs 绑定任何业务逻辑任务产物，"
                           "页面只能猜测请求/响应字段，容易与后端逻辑脱节",
                "task_ids": [task.task_id], "edges": [],
                "suggestion": "在前端任务 inputs 中声明要消费的业务产物（kind=task、task_id、deliverable_id），"
                              "并把对应任务列入 dependencies；页面通过 POST /api/action 使用其真实字段",
            })
    return issues
