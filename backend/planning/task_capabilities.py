"""任务类别、阶段与执行能力之间的唯一映射。

规划侧用它生成 ``capability_requirements.engineering``，执行侧用同一函数判断
冻结任务是否可被原生执行器承接，避免两端各自维护关键词表而漂移。
"""

from __future__ import annotations

IMPLEMENTATION = "engineering.implementation"
VERIFICATION = "engineering.verification"
DESIGN = "engineering.design"
REVIEW = "engineering.review"
INTEGRATION = "engineering.integration"
DOCUMENTATION = "engineering.documentation"
PACKAGING = "engineering.packaging"
RELEASE = "engineering.release"
GENERIC = "engineering.task"

# 原生执行器当前能承接的能力：通用实现任务，以及产出 Python 测试源码的验证任务。
NATIVE_CAPABILITIES = frozenset({IMPLEMENTATION, VERIFICATION})

# 推荐给规划模型与界面使用的类别：其余别名会归一化到同一能力，专家型能力则
# 保留为未支持，让规划阶段提前拦截。
RECOMMENDED_CATEGORIES = ("development", "testing")
RECOMMENDED_STAGES = ("implementation", "build", "testing", "verify")

_CAPABILITY_ALIASES = {
    # 实现类：包含前后端、模块、脚手架等常见别名，模型写出的细分命名同样可执行。
    "implementation": IMPLEMENTATION,
    "develop": IMPLEMENTATION,
    "development": IMPLEMENTATION,
    "build": IMPLEMENTATION,
    "coding": IMPLEMENTATION,
    "code": IMPLEMENTATION,
    "dev": IMPLEMENTATION,
    "feature": IMPLEMENTATION,
    "backend": IMPLEMENTATION,
    "back-end": IMPLEMENTATION,
    "frontend": IMPLEMENTATION,
    "front-end": IMPLEMENTATION,
    "fullstack": IMPLEMENTATION,
    "full-stack": IMPLEMENTATION,
    "api": IMPLEMENTATION,
    "ui": IMPLEMENTATION,
    "web": IMPLEMENTATION,
    "server": IMPLEMENTATION,
    "client": IMPLEMENTATION,
    "service": IMPLEMENTATION,
    "module": IMPLEMENTATION,
    "core": IMPLEMENTATION,
    "foundation": IMPLEMENTATION,
    "setup": IMPLEMENTATION,
    "scaffold": IMPLEMENTATION,
    "tooling": IMPLEMENTATION,
    "refactor": IMPLEMENTATION,
    "fix": IMPLEMENTATION,
    "bugfix": IMPLEMENTATION,
    # 验证类：只有交付物全部是可运行的 Python 测试源码时才真正映射为验证能力。
    "test": VERIFICATION,
    "testing": VERIFICATION,
    "qa": VERIFICATION,
    "verify": VERIFICATION,
    "verification": VERIFICATION,
    "validate": VERIFICATION,
    "validation": VERIFICATION,
    "acceptance": VERIFICATION,
    # 专家型能力：原生执行器尚不能自动配置，保留映射以便规划阶段拦截。
    "design": DESIGN,
    "architecture": DESIGN,
    "analysis": DESIGN,
    "planning": DESIGN,
    "review": REVIEW,
    "audit": REVIEW,
    "integration": INTEGRATION,
    "integrate": INTEGRATION,
    "documentation": DOCUMENTATION,
    "docs": DOCUMENTATION,
    "doc": DOCUMENTATION,
    "delivery": PACKAGING,
    "package": PACKAGING,
    "packaging": PACKAGING,
    "release": RELEASE,
    "deploy": RELEASE,
    "deployment": RELEASE,
    "devops": RELEASE,
}


def _get(item, key):
    if isinstance(item, dict):
        return item.get(key)
    return getattr(item, key, None)


def is_test_target_path(path) -> bool:
    """测试产物：文件名含 test 的 Python 测试源码，或声明式前端浏览器 E2E 场景（*.e2e.json）。"""
    if not isinstance(path, str):
        return False
    normalized = path.replace("\\", "/").casefold()
    if normalized.endswith(".e2e.json"):
        return True
    if not normalized.endswith(".py"):
        return False
    name = normalized.rsplit("/", 1)[-1]
    return "test" in name


def is_test_source_task(task) -> bool:
    deliverables = _get(task, "deliverables") or ()
    return bool(deliverables) and all(
        target and is_test_target_path(target)
        for target in (_get(item, "target_path") for item in deliverables)
    )


def task_capability(task) -> str:
    """把任务类别/阶段归一化为执行能力；未识别命名按普通实现任务处理。"""
    for key in ("category", "stage"):
        label = str(_get(task, key) or "").strip().casefold()
        capability = _CAPABILITY_ALIASES.get(label)
        if capability is None:
            continue
        # 类别写着 testing 但产物不是 Python 测试源码时，原生执行器按普通产物写作执行。
        if capability == VERIFICATION and not is_test_source_task(task):
            continue
        return capability
    return IMPLEMENTATION


def unsupported_capability(task) -> str | None:
    capability = task_capability(task)
    if capability == IMPLEMENTATION:
        return None
    if capability == VERIFICATION and is_test_source_task(task):
        return None
    return capability


def is_documentation_source_task(task) -> bool:
    """文档产出任务：全部交付物为常见文档/数据文件（md/txt/rst/json）。"""
    deliverables = _get(task, "deliverables") or ()
    return bool(deliverables) and all(
        str(_get(item, "target_path") or "").casefold().endswith((".md", ".txt", ".rst", ".json"))
        for item in deliverables
    )


def capability_issues(rows, tasks):
    """返回能力需求中当前原生执行器无法承接的条目。"""
    by_id = {_get(task, "task_id"): task for task in tasks}
    issues = []
    for row in rows:
        task_id, capability = _get(row, "task_id"), _get(row, "capability")
        task = by_id.get(task_id)
        if capability == IMPLEMENTATION:
            continue
        if capability == VERIFICATION and task is not None and is_test_source_task(task):
            continue
        if capability == DOCUMENTATION and task is not None and is_documentation_source_task(task):
            continue
        issues.append({
            "path": f"/capability_requirements/engineering/{task_id}",
            "task_id": task_id,
            "capability": capability,
            "message": f"{task_id} 缺少可执行的能力映射（{capability}）",
        })
    return issues
