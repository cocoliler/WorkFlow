import asyncio
from contextlib import suppress
import logging
from threading import Lock

from backend.discussions.errors import ApiError
from .contracts import change_classification, compile_task_contract, verify_spec
from .incremental import read_impact, replan
from .orchestration import build_plan
from .pm.planner import GraphFailure, ProposalKind, generate_validated_proposal
from .pm.providers.deepseek import _contains_credential
from .pm.staged import StagedPlanner, choose_strategy
from .provider import FIXTURES, offline_real_fixture, open_provider
from .queue import PlanningQueue, PlanningQueueFull
from .repository import QUEUE_CAPACITY
from .se_contracts import PlanningConfig, PlanningMode, SpecRevision, TaskProposal, canonical_json
from .se_contracts.constants import PLANNING_DEADLINE_SECONDS

logger = logging.getLogger(__name__)


def _failure(code, message):
    return {"error": {"code": code, "message": message}}


class PlanningService:
    def __init__(self, repo, spec_handoff, settings, provider_factory=open_provider):
        self.repo, self.spec_handoff, self.settings = repo, spec_handoff, settings
        self.provider_factory = provider_factory
        self._lock = Lock()
        self._scheduled = set()
        self._active = {}
        self._stopping = False
        self._queue = None
        self._dispatcher = None

    def start(self):
        self.repo.migrate()
        self.repo.recover()
        self._stopping = False
        self._scheduled.clear()
        self._queue = PlanningQueue(QUEUE_CAPACITY, self._process)
        self._queue.start()
        self._dispatcher = asyncio.create_task(self._dispatch())

    async def stop(self):
        self._dispatcher.cancel()
        with suppress(asyncio.CancelledError):
            await self._dispatcher
        with self._lock:
            self._stopping = True
            for loop, task in self._active.values():
                loop.call_soon_threadsafe(task.cancel)
        await asyncio.to_thread(self._queue.stop)

    async def _dispatch(self):
        while True:
            try:
                for key in await asyncio.to_thread(self.repo.ready):
                    with self._lock:
                        if key in self._scheduled:
                            continue
                        try:
                            self._scheduled.add(key)
                            self._queue.submit(key)
                        except PlanningQueueFull:
                            self._scheduled.discard(key)
                            break
            except Exception:
                logger.warning("Planning queue polling failed; queued jobs remain durable")
            await asyncio.sleep(0.2)

    def options(self, pid):
        self.repo.projects.get(pid)
        return {"real_configured": bool(self.settings.api_key) or bool(offline_real_fixture()),
                "model": self.settings.planning_model,
                "offline_real_fixture": offline_real_fixture() or None,
                "fixtures": sorted(FIXTURES)}

    def spec_verifiability(self, pid, spec_id):
        revision = self.spec_handoff.specs.get(pid, spec_id)
        report = verify_spec(revision["content"])
        return {
            "spec_revision_id": spec_id,
            "spec_revision": revision["revision"],
            **report,
        }

    def create(self, pid, spec_id, mode, fixture_id, granularity, key, request_id, constraints=(), *, strategy="auto"):
        if mode == "TEST" and fixture_id not in FIXTURES:
            raise ApiError("VALIDATION_FAILED", "未登记的规划 fixture")
        if mode == "REAL" and offline_real_fixture() and offline_real_fixture() not in FIXTURES:
            raise ApiError("VALIDATION_FAILED", "离线真实规划样例未登记",
                           detail={"fixture": offline_real_fixture()})
        source = self.spec_handoff.planning_source(pid, spec_id)
        config = PlanningConfig(model=self.settings.planning_model if mode == "REAL" else "fixture",
                                granularity=granularity, planning_constraints=list(constraints))
        return self.repo.enqueue(pid, source.revision, mode, fixture_id, config, key, request_id,
                                 context=source.provenance, strategy=choose_strategy(source, mode, strategy),
                                 requested_strategy=strategy)

    def get(self, pid, rid):
        return self.repo.get(pid, rid)

    def start_incremental(self, pid, plan_id, spec_id, key, request_id):
        parent = self.repo.get_plan(pid, plan_id)
        impact, source = read_impact(self, pid, parent, require_handoff=True)
        if spec_id != impact["current_spec_revision_id"]:
            raise ApiError("REVISION_CONFLICT", "签收规格已变化，请重新分析影响")
        if not impact["replan_available"]:
            messages = {"SAME_SPEC": "当前计划已使用该签收规格",
                        "TEST_BASE_REQUIRES_REAL_PLAN": "固定样例不能生成带新业务变化的候选，请使用真实规划基准",
                        "MODEL_NOT_CONFIGURED": "后端尚未配置真实规划模型"}
            raise ApiError("RESULT_NOT_READY", messages[impact["replan_unavailable_reason"]], status=409)
        prior = self.get(pid, parent["run_id"])
        config = PlanningConfig.model_validate(prior["config"])
        if parent["mode"] == "REAL":
            config = config.model_copy(update={"model": self.settings.planning_model})
        incremental = {"parent_plan_id": parent["id"], "parent_plan_hash": parent["plan_hash"], "impact": impact}
        return self.repo.enqueue(pid, source.revision, parent["mode"], prior["fixture_id"], config, key, request_id,
                                 context=source.provenance, incremental=incremental)

    def list(self, pid, limit):
        return self.repo.list(pid, limit)

    def plans(self, pid, mode, limit):
        return self.repo.plans(pid, mode, limit)

    def task_contracts(self, pid, plan_id):
        plan = self.repo.get_plan(pid, plan_id)
        source = self._source(plan)
        spec = self._revision_model(source.revision)
        contracts = [
            compile_task_contract(
                task, spec.content,
                verification_profile="static-source/v1",
            )
            for task in plan["proposal"]["tasks"]
        ]
        classification = None
        parent_id = plan.get("parent_plan_id") or (
            plan.get("incremental_review") or {}
        ).get("parent_plan_id")
        if parent_id:
            parent = self.repo.get_plan(pid, parent_id)
            try:
                parent_source = self._source(parent)
                classification = change_classification(
                    parent["proposal"], plan["proposal"],
                    parent_source.revision["content"], source.revision["content"],
                )
            except ApiError:
                classification = None
        return {
            "plan_revision_id": plan_id,
            "spec_revision_id": plan["spec_revision_id"],
            "contracts": contracts,
            "change_classification": classification,
        }

    def cancel(self, pid, rid, request_id):
        result = self.repo.cancel(pid, rid, request_id)
        with self._lock:
            active = self._active.get((pid, rid))
            if active:
                active[0].call_soon_threadsafe(active[1].cancel)
        return result

    def retry(self, pid, rid, key, request_id):
        prior = self.repo.get(pid, rid)
        source = self._source(prior)
        config = PlanningConfig.model_validate(prior["config"])
        if prior["mode"] == "REAL" and config.model != self.settings.planning_model:
            raise ApiError("REVISION_CONFLICT", "已配置模型发生变化，请发起一次新规划")
        return self.repo.enqueue(pid, source.revision, prior["mode"], prior["fixture_id"], config, key, request_id,
                                 retry_of=rid, context=prior["planning_context"], incremental=prior.get("incremental"))

    def _source(self, run):
        source = self.spec_handoff.planning_source(run["project_id"], run["spec_revision_id"])
        if source.revision["content_hash"] != run["spec_hash"]:
            raise ApiError("REVISION_CONFLICT", "规划所绑定的规格摘要不一致")
        pinned = run.get("planning_context")
        if pinned is not None and pinned != source.provenance:
            raise ApiError("REVISION_CONFLICT", "规划所绑定的设计上下文摘要不一致", status=409)
        return source

    def _spec(self, run):
        return self._revision_model(self._source(run).revision)

    @staticmethod
    def _revision_model(row):
        return SpecRevision.model_validate({
            "id": row["id"], "spec_id": row["project_id"], "revision": row["revision"], "content": row["content"],
            "hash": row["content_hash"], "created_at": row["confirmed_at"],
        })

    def _process(self, key):
        pid, rid = key
        try:
            with self._lock:
                if self._stopping:
                    return
            run = self.repo.claim(pid, rid)
            if run is None:
                return
            try:
                status, result = asyncio.run(self._drive(key, run))
            except asyncio.CancelledError:
                status, result = "FAILED", _failure("PROCESS_INTERRUPTED", "规划进程停止，可重试")
            except TimeoutError:
                status, result = "FAILED", _failure("MODEL_TIMEOUT", "规划运行超时")
            except ApiError as error:
                status, result = "FAILED", _failure(error.code, error.message)
            except Exception as error:
                logger.error("Planning worker failure run_id=%s error_type=%s", rid, type(error).__name__)
                status, result = "FAILED", _failure("INTERNAL_ERROR", "规划运行异常")
            self.repo.finish(pid, rid, status, result)
        finally:
            with self._lock:
                self._scheduled.discard(key)

    async def _drive(self, key, run):
        loop, task = asyncio.get_running_loop(), asyncio.current_task()
        with self._lock:
            if self._stopping:
                raise asyncio.CancelledError()
            self._active[key] = (loop, task)
        try:
            if self.repo.get(*key)["status"] != "RUNNING":
                raise asyncio.CancelledError()
            incremental = run.get("incremental")
            needs_model = not incremental or incremental["impact"]["needs_model"]
            if (run["mode"] == "REAL" and needs_model and not self.settings.api_key
                    and not offline_real_fixture()):
                return "FAILED", _failure("MODEL_AUTH", "后端未配置 DEEPSEEK_API_KEY")
            source = self._source(run)
            spec = self._revision_model(source.revision)
            design_context = source.prompt_context() if run.get("planning_context") is not None else None
            config = PlanningConfig.model_validate(run["config"])
            if incremental:
                parent = self.repo.incremental_parent(run)
                if not needs_model:
                    return await replan(parent, incremental["impact"], source, spec, config, None, secret=None)
                async with asyncio.timeout(PLANNING_DEADLINE_SECONDS):
                    async with self.provider_factory(self.settings, "REAL", None) as provider:
                        return await replan(parent, incremental["impact"], source, spec, config, provider,
                                            secret=self.settings.api_key)
            if (run["mode"] == "REAL" and self.settings.api_key and
                    any(_contains_credential(value, self.settings.api_key)
                        for value in (spec.content.to_json(), config.to_json(),
                                      canonical_json(design_context)))):
                return "FAILED", _failure("MODEL_INPUT_CREDENTIAL", "规划输入含模型凭据，请修订并重新签收")
            async with asyncio.timeout(PLANNING_DEADLINE_SECONDS):
                async with self.provider_factory(self.settings, run["mode"], run["fixture_id"]) as provider:
                    if run["strategy"] == "STAGED":
                        def checkpoint(expected, state, unit, event):
                            if not self.repo.checkpoint(*key, expected, state, unit, event):
                                raise asyncio.CancelledError()

                        return await StagedPlanner(source, spec, config, provider, self.repo.stages(*key),
                                                   checkpoint, secret=self.settings.api_key).run()
                    result = await generate_validated_proposal(spec, config, PlanningMode(run["mode"]), provider,
                                                               fixture_id=run["fixture_id"], design_context=design_context)
            return self._outcome(spec, result)
        finally:
            with self._lock:
                self._active.pop(key, None)

    @staticmethod
    def _outcome(spec, result):
        report = result.latest_report_check
        proposal = result.proposal
        attempts = [{
            "index": item.index, "elapsed_ms": round(item.elapsed_seconds * 1000),
            "finish_reason": item.finish_reason if item.finish_reason in {"stop", "length", "content_filter"} else None,
            "error_code": item.error_code.value if item.error_code else None, "prompt_hash": item.prompt_hash,
            "response_hash": item.response_hash, "usage_unknown": item.usage_unknown,
        } for item in result.diagnostics]
        covered = {ref for task in proposal.tasks for ref in task.source_requirement_ids} if proposal else set()
        missing = [rid for rid in spec.content.requirement_ids if rid not in covered]
        details = {
            "attempts": attempts, "usage": result.usage.model_dump(mode="json"), "uncovered_requirement_ids": missing,
            "spec_verifiability": verify_spec(spec.content),
            "proposal": proposal.model_dump(mode="json") if proposal else None,
            "validation_report": report.report.model_dump(mode="json", by_alias=True) if report and report.report else None,
        }
        if result.error:
            return "FAILED", {**details, "error": result.error.model_dump(mode="json", exclude={"provider_request_id"})}
        if result.graph_failure:
            code = "INTERNAL_ERROR" if result.graph_failure is GraphFailure.VALIDATOR_ERROR else "MODEL_SCHEMA"
            return "FAILED", {**details, **_failure(code, "候选未通过编排校验")}
        if result.kind is ProposalKind.NEEDS_INPUT:
            return "NEEDS_INPUT", details
        if proposal is None:
            return "FAILED", {**details, **_failure("MODEL_EMPTY", "模型返回空候选")}
        if missing:
            return "FAILED", {**details, **_failure("REQUIREMENT_COVERAGE", "候选未覆盖完整规格，不能应用")}
        return "SUCCEEDED", details

    def apply(self, pid, rid, expected_revision, assumptions, request_id):
        run = self.repo.get(pid, rid)
        if run.get("incremental"):
            raise ApiError("RESULT_NOT_READY", "增量候选需要打开审核草稿并确认差异", status=409)
        if run["status"] != "SUCCEEDED":
            raise ApiError("RESULT_NOT_READY", "仅已通过校验的候选可应用", status=409)
        result = run["result"]
        proposal = TaskProposal.model_validate(result["proposal"])
        if len(assumptions) != len(set(assumptions)) or set(assumptions) != set(proposal.low_assumption_ids):
            raise ApiError("VALIDATION_FAILED", "请确认候选中的全部低影响假设")
        spec = self._spec(run)
        policy = PlanningConfig.model_validate(run["config"]).policy
        derivation = build_plan(proposal.tasks, spec.content, policy)
        if not derivation.validation_report.valid or proposal.is_blocked or result["uncovered_requirement_ids"]:
            raise ApiError("RESULT_NOT_READY", "候选未满足应用条件", status=409)
        return self.repo.freeze(pid, rid, expected_revision, sorted(assumptions),
                                derivation.model_dump(mode="json", by_alias=True), request_id)
