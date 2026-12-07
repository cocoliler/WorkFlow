"""兼容旧导入路径，任务契约由 SE-lib 导出的镜像统一提供。"""

from .generated.tasks import (
    AssumptionImpact,
    Deliverable,
    EstimatedEffort,
    InputRef,
    SpecInput,
    Task,
    TaskAssumption,
    TaskInput,
    TaskPriority,
    TaskProposal,
)
from .generated.tasks import __all__ as __all__
