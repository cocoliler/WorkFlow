"""按签收版本读取工程规划所需的设计摘要和模块资料。"""

from dataclasses import dataclass, field

from backend.discussions.errors import ApiError
from backend.discussions.project_design import design_view, module_view

CONTEXT_VERSION = "planning-context-v1"


def _select(value, fields):
    return {key: value[key] for key in fields if key in value}


def _confirmed_decisions(package):
    fields = ("id", "topic", "conclusion", "rationale", "module_ids", "requirement_ids", "source_seqs")
    return [_select(item, fields) for item in package["decisions"] if item["status"] == "accepted"]


def _interface_contract(package):
    """设计包里以 custom_sections.interface_contract 登记的接口契约（面向实现与测试的共同约束）。"""
    custom = (package or {}).get("design", {}).get("custom_sections", {}) or {}
    value = custom.get("interface_contract")
    if isinstance(value, str):
        return [value] if value else []
    return [item for item in value if isinstance(item, str) and item] if isinstance(value, (list, tuple)) else []


@dataclass(frozen=True)
class PlanningContext:
    handoff: dict = field(repr=False)
    package: dict | None = field(repr=False)
    package_hash: str | None

    @property
    def revision(self):
        return self.handoff["revision"]

    @property
    def has_design(self):
        if self.package is None:
            return False
        design = self.package["design"]
        custom = design.get("custom_sections", {})
        return bool(
            self.package["modules"] or any(item["status"] == "accepted" for item in self.package["decisions"])
            or any(design.get(key) for key in ("positioning", "scope_in", "scope_out", "boundaries",
                                              "external_dependencies", "constraints", "business_flows"))
            or any(custom.get(key) for key in ("project_type", "technical_architecture", "architecture"))
        )

    @property
    def provenance(self):
        manifest = self.handoff["manifest"]
        has_design = self.has_design
        return {
            "version": CONTEXT_VERSION,
            "mode": "DESIGN_PACKAGE" if has_design else "SPEC_ONLY",
            "reason": (None if has_design else
                       "MISSING_DESIGN_PACKAGE" if self.package is None else "DESIGN_DETAILS_UNAVAILABLE"),
            "spec_revision_id": self.revision["id"],
            "spec_hash": self.revision["content_hash"],
            "bundle_id": manifest["bundle_id"],
            "engineering_context_hash": manifest["engineering_context_hash"],
            "design_package_hash": self.package_hash,
            "module_count": len(self.package["modules"]) if self.package else 0,
        }

    def _global_design(self):
        if not self.has_design:
            return None
        view = design_view(self.package)
        design = view["design"]
        custom = design.get("custom_sections", {})
        trace = self.package["traceability"]["requirements"]
        modules = [_select(item, ("id", "name", "parent_id", "child_ids", "depends_on", "interacts_with",
                                  "status", "objective", "interfaces", "requirement_ids"))
                   for item in self.package["modules"]]
        result = {
            "project_type": custom.get("project_type"),
            "module_index": modules,
            "architecture": {
                **_select(custom, ("technical_architecture", "architecture")),
                **_select(design, ("boundaries", "external_dependencies")),
            },
            **_select(design, ("positioning", "scope_in", "scope_out", "constraints")),
            "confirmed_decisions": _confirmed_decisions(self.package),
            "flow_index": view["flow_index"],
            "global_requirement_ids": [key for key, item in trace.items() if item["scope"] == "global"],
            "nonfunctional_requirement_ids": [item["id"] for item in self.revision["content"]["requirements"]
                                              if item["kind"] == "nonfunctional"],
            "interface_refs": self.handoff["engineering_context"].get("interface_refs", []),
        }
        if contract := _interface_contract(self.package):
            result["interface_contract"] = contract
        return result

    def global_context(self):
        spec = self.revision["content"]
        return {
            "source": self.provenance,
            "spec_summary": {
                **_select(spec, ("product_name", "background", "goals", "target_users", "delivery_requirements",
                                 "acceptance_criteria", "technical_constraints", "development_constraints")),
                "nonfunctional_requirements": [item for item in spec["requirements"]
                                               if item["kind"] == "nonfunctional"],
            },
            "design": self._global_design(),
        }

    def prompt_context(self):
        # 现有 PM 的 spec 已携带全部需求和验收，补充包只传全局设计投影。
        if not self.has_design:
            return None
        return {"source": self.provenance, "design": self._global_design()}

    def module_context(self, module_id, *, include_review=False):
        if self.package is None:
            raise ApiError("NOT_FOUND", "此历史规格没有结构化模块视图", status=404)
        detail = module_view(self.package, module_id)
        module = detail["module"]
        trace = self.package["traceability"]["requirements"]
        spec = self.revision["content"]
        global_ids = {key for key, item in trace.items() if item["scope"] == "global"}
        scoped_ids = {item["id"] for item in detail["requirements"]}
        sources = self.handoff["requirement_sources"]
        neighbors = []
        for item in self.package["modules"]:
            peer = item["id"]
            relations = [label for label, matches in (
                ("upstream", peer in module["depends_on"]),
                ("downstream", module_id in item["depends_on"]),
                ("interface_peer", peer in module["interacts_with"] or module_id in item["interacts_with"]),
            ) if matches]
            if relations and peer != module_id:
                neighbors.append({**_select(item, ("id", "name", "interfaces")), "relations": relations})
        context = {
            "source": self.provenance,
            **_select(detail, ("module", "requirements", "global_constraints", "spec_constraints", "scenarios",
                               "flows", "external_dependencies", "boundaries", "risks", "open_questions")),
            "global_requirements": [item for item in spec["requirements"] if item["id"] in global_ids],
            "requirement_sources": {key: value for key, value in sources.items() if key in scoped_ids | global_ids},
            "confirmed_decisions": [
                item for item in _confirmed_decisions(self.package)
                if module_id in item["module_ids"]
                or bool(set(item["requirement_ids"]) & (scoped_ids | global_ids))
                or not (item["module_ids"] or item["requirement_ids"])
            ],
            "related_interfaces": neighbors,
        }
        if contract := _interface_contract(self.package):
            context["interface_contract"] = contract
        if include_review:
            # 原 HTTP 视图仍展示评审与设计来源；PM 模块切片只返回规划所需资料。
            return {**detail, **context, "source": detail["source"], "planning_context": self.provenance}
        return context
