const state = {
  runs: [],
  profiles: [],
  snapshot: null,
  liveSnapshot: null,
  events: [],
  selectedRunId: null,
  selectedTaskId: null,
  activeTab: "overview",
  eventSource: null,
  pollTimer: null,
  refreshTimer: null,
  replayAt: null,
  currentSeq: 0,
  streamState: "closed",
  report: null,
  compareRunId: null,
  compareReport: null,
  highlightEventIds: new Set(),
  pendingApprovalId: null,
  submitting: false,
  context: null,
  gapBackfillSeq: null,
  // `workflow_run_id` 是 FlowStudio 讨论工作台 WORKFLOW_OBSERVATORY_URL 链接使用的参数名。
  preferredRunId:
    new URLSearchParams(window.location.search).get("run") ||
    new URLSearchParams(window.location.search).get("workflow_run_id"),
  preferredTab:
    new URLSearchParams(window.location.search).get("tab") || "overview",
  // 证据链接：`?run=…&task=T03&tab=timeline` 可被复盘、工单、验收记录直接引用。
  preferredTaskId: new URLSearchParams(window.location.search).get("task"),
};

class ApiError extends Error {
  constructor(message, { code = "UNKNOWN", retryable = false, path = null, status = 0 } = {}) {
    super(message);
    this.name = "ApiError";
    this.code = code;
    this.retryable = retryable;
    this.path = path;
    this.status = status;
  }
}

const terminalStatuses = new Set(["SUCCEEDED", "FAILED", "CANCELED"]);
const statusLabels = {
  CREATED: "已创建",
  QUEUED: "排队中",
  RUNNING: "运行中",
  PAUSING: "暂停中",
  PAUSED: "已暂停",
  CANCELING: "取消中",
  CANCELED: "已取消",
  SUCCEEDED: "已完成",
  FAILED: "失败",
  INTERRUPTED: "已中断",
  PENDING: "待执行",
  READY: "就绪",
  WAITING_APPROVAL: "待审批",
  BLOCKED: "已阻塞",
  SKIPPED: "已跳过",
  STARTED: "运行中",
  TIMED_OUT: "已超时",
  ABANDONED: "已放弃",
  APPROVED: "已通过",
  REJECTED: "已驳回",
  PENDING_APPROVAL: "待审批",
  REQUESTED: "已请求",
  DENIED: "已拒绝",
  VALID: "校验通过",
};

const scenarioLabels = {
  success: "正常执行",
  retry: "失败重试",
  approval: "人工审批",
};

const elements = {};

document.addEventListener("DOMContentLoaded", () => {
  cacheElements();
  bindStaticEvents();
  initialize().catch((error) => {
    showToast(error.message, true);
    setStreamState("degraded", "初始化失败");
  });
});

function cacheElements() {
  for (const id of [
    "profileSelect",
    "scenarioSelect",
    "createRunButton",
    "refreshRunsButton",
    "runsList",
    "runBreadcrumb",
    "runTitle",
    "runStatus",
    "runModeBadge",
    "runNotices",
    "runMeta",
    "runActions",
    "metricsStrip",
    "overviewPanel",
    "timelinePanel",
    "postmortemPanel",
    "flowViewport",
    "flowBoard",
    "edgeLayer",
    "emptyState",
    "inspector",
    "streamState",
    "replayBanner",
    "replaySeq",
    "exitReplayButton",
    "eventTimeline",
    "reloadEventsButton",
    "replayRange",
    "replayRangeLabel",
    "postmortemContent",
    "toast",
  ]) {
    elements[id] = document.getElementById(id);
  }
}

function bindStaticEvents() {
  elements.createRunButton.addEventListener("click", createRun);
  elements.profileSelect.addEventListener("change", updateScenarioAvailability);
  elements.refreshRunsButton.addEventListener("click", () => refreshRuns());
  elements.reloadEventsButton.addEventListener("click", () => loadEvents(true));
  elements.exitReplayButton.addEventListener("click", exitReplay);
  elements.replayRange.addEventListener("input", () => {
    elements.replayRangeLabel.textContent = `seq ${elements.replayRange.value}`;
  });
  elements.replayRange.addEventListener("change", () => {
    loadReplay(Number(elements.replayRange.value)).catch(handleError);
  });

  document.querySelectorAll(".tab").forEach((button) => {
    button.addEventListener("click", () => switchTab(button.dataset.tab));
  });

  elements.runActions.addEventListener("click", (event) => {
    const button = event.target.closest("[data-run-action]");
    if (!button) return;
    performRunAction(button.dataset.runAction).catch(handleError);
  });

  elements.flowBoard.addEventListener("click", (event) => {
    const card = event.target.closest("[data-task-id]");
    if (!card) return;
    state.selectedTaskId = card.dataset.taskId;
    renderFlow();
    syncLocation();
  });

  elements.inspector.addEventListener("click", (event) => {
    const taskButton = event.target.closest("[data-task-action]");
    if (taskButton) {
      submitTaskAction(taskButton).catch(handleError);
      return;
    }
    const artifactLink = event.target.closest("[data-artifact-id]");
    if (artifactLink) {
      downloadArtifact(artifactLink.dataset.artifactId).catch(handleError);
      return;
    }
    const exportButton = event.target.closest("[data-export-report]");
    if (exportButton) {
      exportReport();
    }
  });

  elements.postmortemContent.addEventListener("click", (event) => {
    const jump = event.target.closest("[data-report-jump]");
    if (jump) {
      if (jump.dataset.reportJump === "task") {
        jumpToTask(jump.dataset.jumpValue);
      } else if (jump.dataset.reportJump === "events") {
        let ids = [];
        try {
          ids = JSON.parse(jump.dataset.jumpValue || "[]");
        } catch (error) {
          ids = [];
        }
        highlightEvents(ids);
      }
      return;
    }
    const artifact = event.target.closest("[data-artifact-id]");
    if (artifact) {
      downloadArtifact(artifact.dataset.artifactId).catch(handleError);
      return;
    }
    if (event.target.closest("[data-export-markdown]")) {
      exportReportMarkdown().catch(handleError);
      return;
    }
    if (event.target.closest("[data-export-report]")) {
      exportReport();
    }
  });

  elements.postmortemContent.addEventListener("change", (event) => {
    const select = event.target.closest("[data-compare-select]");
    if (!select) return;
    loadCompareReport(select.value).catch(handleError);
  });

  window.addEventListener("resize", updateEdges);
  if ("ResizeObserver" in window) {
    new ResizeObserver(updateEdges).observe(elements.flowBoard);
  }
}

async function initialize() {
  await loadProfiles();
  await refreshRuns();
  if (
    state.preferredTab !== state.activeTab &&
    ["timeline", "postmortem"].includes(state.preferredTab)
  ) {
    switchTab(state.preferredTab);
  }
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
    ...options,
  });
  const contentType = response.headers.get("content-type") || "";
  const body = contentType.includes("application/json")
    ? await response.json()
    : await response.text();
  if (!response.ok) {
    const detail = (body && typeof body === "object" && body.error) || {};
    throw new ApiError(detail.message || String(body || `HTTP ${response.status}`), {
      code: detail.code || `HTTP_${response.status}`,
      retryable: detail.retryable === true,
      path: typeof detail.path === "string" ? detail.path : null,
      status: response.status,
    });
  }
  return body;
}

function encodeId(value) {
  return encodeURIComponent(String(value));
}

function newIdempotencyKey() {
  if (window.crypto?.randomUUID) return window.crypto.randomUUID();
  return `key-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function selectedSummary() {
  return state.runs.find((run) => run.id === state.selectedRunId) || null;
}

function isExecutionRun() {
  return selectedSummary()?.source === "execution";
}

/**
 * F0：命令信封。真实/Mock 执行 Run 必须带 expected_seq 与 Idempotency-Key，
 * 演示 Run 只发 action/reason（后端 SimulationManager 只读这两个字段）。
 */
async function sendCommand({ kind, taskId, action, reason, approvalId }) {
  const live = state.liveSnapshot || state.snapshot;
  if (!live) throw new ApiError("尚未选择 Run", { code: "NO_RUN" });
  const body = { action, reason: reason || `UI ${action}` };
  const headers = {};
  if (isExecutionRun()) {
    body.expected_seq = live.run.snapshot_seq;
    if (approvalId) body.approval_id = approvalId;
    headers["Idempotency-Key"] = newIdempotencyKey();
  }
  const path = kind === "task"
    ? `/api/v1/runs/${encodeId(state.selectedRunId)}/tasks/${encodeId(taskId)}/actions`
    : `/api/v1/runs/${encodeId(state.selectedRunId)}/actions`;
  const snapshot = await api(path, {
    method: "POST",
    headers,
    body: JSON.stringify(body),
  });
  if (snapshot?.run) applySnapshot(snapshot);
  return snapshot;
}

function applySnapshot(snapshot) {
  state.liveSnapshot = snapshot;
  state.currentSeq = snapshot.run.snapshot_seq;
  if (state.replayAt === null) {
    state.snapshot = snapshot;
    renderAll();
  }
  renderRuns();
}

/**
 * 执行 Run 的可操作性只认服务端：`/context.task_actions` 与 `snapshot.allowed_actions`。
 * 演示 Run 的服务端不提供 `task_actions`，这里只为演示流程推导一次。
 */
async function loadContext() {
  state.context = null;
  if (!state.selectedRunId || !isExecutionRun()) return;
  try {
    state.context = await api(`/api/v1/runs/${encodeId(state.selectedRunId)}/context`);
  } catch (error) {
    if (!(error instanceof ApiError) || error.code !== "RUN_NOT_FOUND") {
      console.error(error);
    }
  }
}

function taskActionsFor(taskId) {
  if (isExecutionRun()) {
    return state.context?.task_actions?.[taskId] || [];
  }
  const task = state.snapshot?.tasks.find((item) => item.task_id === taskId);
  if (!task) return [];
  const actions = [];
  if (["FAILED", "BLOCKED"].includes(task.status)) actions.push("retry");
  if (task.status === "WAITING_APPROVAL") actions.push("approve", "reject");
  return actions;
}

/** 附录 A：错误码 → 前端处理策略（刷新 / 返回列表 / 可重试 / 仅提示）。 */
const commandErrorHints = {
  STALE_SNAPSHOT: { refresh: true, message: "状态已变化，已刷新。请确认最新状态后重新操作。" },
  ACTION_NOT_ALLOWED: { refresh: true, message: "当前状态不允许该操作，已刷新。" },
  IDEMPOTENCY_CONFLICT: { refresh: true, message: "同一次提交的内容已变更，请重新提交（已换用新的幂等键）。" },
  EVENT_ID_CONFLICT: { refresh: true, message: "事件 ID 冲突，已刷新事件账本。" },
  ARTIFACT_INVALID: { refresh: true, message: "产物摘要或元数据不一致，已刷新。" },
  EXECUTION_ALREADY_RUNNING: {
    message: "数据目录已被另一个执行服务占用，请更换 --data-dir 后重新启动。",
  },
  ORIGIN_FORBIDDEN: { message: "请使用 127.0.0.1 访问本页面，非同源请求会被拒绝。" },
  SOURCE_MISMATCH: { message: "来源与绑定不一致，请检查表单中的来源字段。" },
  INVALID_BINDING: { message: "执行绑定无效，请检查 binding_id 与 profile 版本。" },
  EXECUTOR_UNAVAILABLE: { message: "执行器尚未登记，真实执行暂时不可用。" },
  SOURCE_UNAVAILABLE: { retry: true, message: "上游服务不可达，请确认 A/B 服务与配置后重试。" },
  EXECUTION_NOT_CONFIGURED: {
    retry: true,
    message: "执行服务未配置，请用 --execution-config 启动后重试。",
  },
  RUN_NOT_FOUND: { back: true, message: "该 Run 已不存在，已返回运行列表。" },
};

function commandErrorInfo(error) {
  const hint = commandErrorHints[error.code] || {};
  const suffix = error.path ? `（${error.path}）` : "";
  return { ...hint, message: hint.message ? `${hint.message}${suffix}` : `${error.message}${suffix}` };
}

/**
 * 附录 B 的命令通道：点击前重取实时快照 → 校验可操作性 → 带 expected_seq/幂等键发送
 * → 用响应快照替换本地 → 用新 snapshot_seq 重订 SSE。任何失败都不自动重发。
 */
async function runCommand({ kind, taskId, action, reason, approvalId, successMessage }) {
  if (state.replayAt !== null) {
    showToast("回放模式为只读，操作已禁用", true);
    return null;
  }
  if (state.submitting) return null;
  state.submitting = true;
  try {
    await refreshLiveSnapshotOnly();
    const allowed =
      kind === "task" ? taskActionsFor(taskId) : state.liveSnapshot?.allowed_actions || [];
    if (!allowed.includes(action)) {
      showToast("当前状态不允许该操作，已刷新", true);
      await refreshSnapshot();
      renderAll();
      return null;
    }
    const snapshot = await sendCommand({ kind, taskId, action, reason, approvalId });
    if (snapshot?.run) {
      applySnapshot(snapshot);
      connectStream();
    }
    if (successMessage) showToast(successMessage);
    scheduleRefresh(120);
    return snapshot;
  } catch (error) {
    if (!(error instanceof ApiError)) throw error;
    const info = commandErrorInfo(error);
    showToast(info.message, true);
    if (info.refresh) {
      await refreshSnapshot();
      await loadEvents(true).catch(() => {});
      renderAll();
    }
    if (info.back) await refreshRuns();
    return null;
  } finally {
    state.submitting = false;
  }
}

async function loadProfiles() {
  const data = await api("/api/v1/workflows/profiles");
  state.profiles = data.profiles || [];
  elements.profileSelect.innerHTML = state.profiles
    .map(
      (profile) =>
        `<option value="${escapeHtml(profile.id)}">${escapeHtml(profile.display_name)} · ${escapeHtml(profile.version)}</option>`,
    )
    .join("");
  updateScenarioAvailability();
}

function updateScenarioAvailability() {
  const profile = state.profiles.find(
    (item) => item.id === elements.profileSelect.value,
  );
  const approvalOption = elements.scenarioSelect.querySelector(
    'option[value="approval"]',
  );
  const available = Boolean(profile?.approvals?.length);
  approvalOption.disabled = !available;
  approvalOption.textContent = available
    ? "人工审批"
    : "人工审批（当前配置未启用）";
  if (!available && elements.scenarioSelect.value === "approval") {
    elements.scenarioSelect.value = "success";
  }
}

async function refreshRuns(options = {}) {
  const data = await api("/api/v1/runs");
  state.runs = data.runs || [];
  renderRuns();
  if (onWorkspaceRoute()) return; // 项目页自己拉数据，运行视图不抢选
  const requested = options.selectId;
  const target =
    requested ||
    state.preferredRunId ||
    state.selectedRunId ||
    (state.runs.length ? state.runs[0].id : null);
  if (target && target !== state.selectedRunId) {
    await selectRun(target);
  } else if (target && !state.snapshot) {
    await selectRun(target);
  }
}

function renderRuns() {
  if (!state.runs.length) {
    elements.runsList.innerHTML =
      '<div class="inspector-empty">还没有 Run。启动一个演示 Run 开始观察。</div>';
    return;
  }
  elements.runsList.innerHTML = state.runs
    .map((run) => {
      const profile =
        state.profiles.find((item) => item.id === run.profile_id)?.display_name ||
        run.profile_id;
      return `
        <button class="run-item ${run.id === state.selectedRunId ? "active" : ""}"
                data-run-id="${escapeHtml(run.id)}">
          <div class="run-item-top">
            <span class="run-item-title">${escapeHtml(shortRunId(run.id))}</span>
            <span class="status-badge status-${statusClass(run.status)}">${escapeHtml(statusLabel(run.status))}</span>
          </div>
          <div class="run-item-profile">${escapeHtml(profile)}${modeBadge(run)}</div>
          <div class="run-item-bottom">
            <span class="run-item-meta">${escapeHtml(formatTime(run.created_at))}</span>
            <span class="mini-progress"><span style="width:${clamp(run.progress, 0, 100)}%"></span></span>
          </div>
        </button>
      `;
    })
    .join("");
  elements.runsList.querySelectorAll("[data-run-id]").forEach((button) => {
    button.addEventListener("click", () => {
      selectRun(button.dataset.runId).catch(handleError);
    });
  });
}

async function selectRun(runId) {
  if (!runId) return;
  closeStream();
  stopPolling();
  state.selectedRunId = runId;
  state.selectedTaskId = null;
  state.replayAt = null;
  state.events = [];
  state.report = null;
  state.compareRunId = null;
  state.compareReport = null;
  state.highlightEventIds = new Set();
  state.context = null;
  state.gapBackfillSeq = null;
  const snapshot = await api(`/api/v1/runs/${encodeId(runId)}`);
  state.snapshot = snapshot;
  state.liveSnapshot = snapshot;
  state.currentSeq = snapshot.run.snapshot_seq;
  // 深链指定的任务仍然只做“选中”，不改变任何状态判断；只生效一次，切 Run 后不再粘住。
  if (state.preferredTaskId && snapshot.tasks.some((item) => item.task_id === state.preferredTaskId)) {
    state.selectedTaskId = state.preferredTaskId;
  }
  state.preferredTaskId = null;
  await loadContext();
  renderAll();
  await loadEvents();
  if (terminalStatuses.has(snapshot.run.status)) {
    setStreamState("closed", "已结束");
  } else {
    connectStream();
  }
  renderRuns();
  syncLocation();
  if (state.activeTab === "postmortem") {
    await loadPostmortem();
  }
}

function modeBadge(run) {
  if (!run) return "";
  if (run.source === "execution") {
    return run.mode === "REAL"
      ? '<span class="mode-badge mode-real">真实执行</span>'
      : '<span class="mode-badge mode-mock">Mock 执行</span>';
  }
  return '<span class="mode-badge mode-demo">演示</span>';
}

function renderAll() {
  renderHeader();
  renderMetrics();
  renderFlow();
  renderTimeline();
  updateReplayControls();
}

function modeInfo(run) {
  if (!run || run.source !== "execution") return { className: "mode-demo", text: "演示" };
  return run.mode === "REAL"
    ? { className: "mode-real", text: "真实执行" }
    : { className: "mode-mock", text: "Mock 执行" };
}

function renderHeader() {
  const snapshot = state.snapshot;
  if (!snapshot) {
    elements.runBreadcrumb.textContent = "选择一条运行记录";
    elements.runTitle.textContent = "Workflow Run";
    elements.runStatus.className = "status-badge status-neutral";
    elements.runStatus.textContent = "未选择";
    elements.runModeBadge.classList.add("hidden");
    elements.runMeta.textContent = "从左侧选择 Run 或创建一个新 Run。";
    elements.runActions.innerHTML = "";
    elements.runNotices.innerHTML = "";
    return;
  }
  const run = snapshot.run;
  const summary = selectedSummary();
  const profile =
    state.profiles.find((item) => item.id === run.profile_id)?.display_name ||
    run.profile_id;
  const scenario = snapshot.tasks.length ? deriveScenario(run.id) : "";
  elements.runBreadcrumb.textContent = `运行记录 / ${profile}${scenario ? ` / ${scenario}` : ""}`;
  elements.runTitle.textContent = shortRunId(run.id);
  elements.runStatus.className = `status-badge status-${statusClass(run.status)}`;
  elements.runStatus.textContent = statusLabel(run.status);
  const mode = modeInfo(summary);
  elements.runModeBadge.className = `mode-badge ${mode.className}`;
  elements.runModeBadge.textContent = mode.text;
  elements.runMeta.textContent = `Plan ${run.plan_revision_id} · Profile ${run.profile_version} · seq ${run.snapshot_seq} · ${run.correlation_id}`;

  // 回放只提供查看：即使快照里仍有 allowed_actions，也不渲染任何操作控件
  const actions = [];
  if (state.replayAt === null) {
    if (snapshot.allowed_actions.includes("pause")) {
      actions.push(actionButton("pause", "暂停"));
    }
    if (snapshot.allowed_actions.includes("resume")) {
      actions.push(actionButton("resume", "继续"));
    }
    if (
      snapshot.allowed_actions.includes("cancel") &&
      !terminalStatuses.has(run.status)
    ) {
      actions.push(actionButton("cancel", "取消", "button-danger"));
    }
  }
  elements.runActions.innerHTML = actions.join("");
  renderNotices();
}

function renderNotices() {
  const run = state.snapshot?.run;
  const summary = selectedSummary();
  const notices = [];
  if (state.replayAt !== null) {
    notices.push({
      kind: "info",
      text: `只读回放：正在查看 seq ${state.replayAt} 的历史快照，所有操作已禁用。`,
    });
  }
  if (run?.status === "INTERRUPTED") {
    notices.push({
      kind: "warning",
      text: "服务重启导致运行中断：仅可继续或取消；需要重试的任务请确认工作区后再操作。",
    });
  }
  if (summary?.source === "execution" && summary.mode === "REAL") {
    notices.push({
      kind: "danger",
      text: "真实执行模式：命令会启动本机编码代理并写入隔离工作区。",
    });
  }
  elements.runNotices.innerHTML = notices
    .map((notice) => `<div class="notice notice-${notice.kind}">${escapeHtml(notice.text)}</div>`)
    .join("");
}

function actionButton(action, label, extraClass = "button-secondary") {
  return `<button class="button ${extraClass}" data-run-action="${escapeHtml(action)}">${escapeHtml(label)}</button>`;
}

function deriveScenario(runId) {
  const runSummary = state.runs.find((run) => run.id === runId);
  if (!runSummary) return "";
  if (state.snapshot?.approvals?.length) return "人工审批";
  if (state.snapshot?.attempts?.some((attempt) => attempt.attempt_no > 1)) {
    return "失败重试";
  }
  return "正常完成";
}

function renderMetrics() {
  const snapshot = state.snapshot;
  if (!snapshot) {
    elements.metricsStrip.innerHTML = "";
    return;
  }
  const run = snapshot.run;
  const counters = snapshot.counters;
  const progress = counters.total
    ? Math.round(
        (100 * (counters.completed + counters.failed + counters.blocked)) /
          counters.total,
      )
    : 0;
  const elapsed = elapsedMs(run.started_at, run.ended_at);
  elements.metricsStrip.innerHTML = [
    metricCard("执行进度", `${progress}%`, `${counters.completed}/${counters.total} 个任务完成`),
    metricCard("运行耗时", formatDuration(elapsed), run.started_at ? `开始于 ${formatTime(run.started_at)}` : "尚未启动"),
    metricCard("Attempt", String(snapshot.attempts.length), `${counters.failed} 个失败 · ${counters.retrying} 个重试中`),
    metricCard("工具调用", String(snapshot.tools.length), `${snapshot.artifacts.length} 份产物 · ${snapshot.approvals.filter((item) => item.status === "PENDING").length} 个待审批`),
  ].join("");
}

function metricCard(label, value, detail) {
  return `
    <article class="metric-card">
      <div class="metric-label">${escapeHtml(label)}</div>
      <div class="metric-value">${escapeHtml(value)}</div>
      <div class="metric-detail">${escapeHtml(detail)}</div>
    </article>
  `;
}

function renderFlow() {
  const snapshot = state.snapshot;
  if (!snapshot) {
    elements.emptyState.classList.remove("hidden");
    elements.flowBoard.querySelectorAll(".stage-column").forEach((node) => node.remove());
    elements.edgeLayer.innerHTML = "";
    renderInspector();
    return;
  }
  elements.emptyState.classList.add("hidden");
  const profile = state.profiles.find(
    (item) => item.id === snapshot.run.profile_id,
  );
  const stages = (profile?.stages || []).slice().sort((a, b) => a.order - b.order);
  const knownStageIds = new Set(stages.map((stage) => stage.id));
  for (const task of snapshot.tasks) {
    if (!knownStageIds.has(task.stage_id)) {
      stages.push({ id: task.stage_id, name: task.stage_id, order: stages.length });
      knownStageIds.add(task.stage_id);
    }
  }

  if (!state.selectedTaskId || !snapshot.tasks.some((task) => task.task_id === state.selectedTaskId)) {
    state.selectedTaskId =
      snapshot.tasks.find((task) =>
        ["RUNNING", "WAITING_APPROVAL", "FAILED", "BLOCKED"].includes(task.status),
      )?.task_id || snapshot.tasks[0]?.task_id || null;
  }

  elements.flowBoard.querySelectorAll(".stage-column").forEach((node) => node.remove());
  const columns = stages
    .map((stage, index) => {
      const tasks = snapshot.tasks.filter((task) => task.stage_id === stage.id);
      return `
        <section class="stage-column" data-stage-id="${escapeHtml(stage.id)}">
          <div class="stage-heading">
            <span class="stage-index">${String(index + 1).padStart(2, "0")}</span>
            <span>${escapeHtml(stage.name)}</span>
          </div>
          <div class="stage-tasks">
            ${tasks.map(taskCard).join("")}
          </div>
        </section>
      `;
    })
    .join("");
  elements.flowBoard.insertAdjacentHTML("beforeend", columns);
  elements.replayBanner.classList.toggle("hidden", state.replayAt === null);
  requestAnimationFrame(updateEdges);
  renderInspector();
}

function taskCard(task) {
  const attempts = state.snapshot.attempts.filter(
    (attempt) => attempt.task_id === task.task_id,
  );
  const tools = state.snapshot.tools.filter((tool) => tool.task_id === task.task_id);
  const artifacts = state.snapshot.artifacts.filter(
    (artifact) => artifact.producer_task_id === task.task_id,
  );
  return `
    <button class="task-card status-${statusClass(task.status)} ${task.task_id === state.selectedTaskId ? "selected" : ""}"
            data-task-id="${escapeHtml(task.task_id)}">
      <div class="task-card-top">
        <span class="task-title">${escapeHtml(task.name)}</span>
        <i class="task-status-dot status-${statusClass(task.status)}"></i>
      </div>
      <div class="task-id">${escapeHtml(task.task_id)}</div>
      <div class="task-stats">
        <span>Attempt <strong>${attempts.length}</strong></span>
        <span>工具 <strong>${tools.length}</strong></span>
        <span>产物 <strong>${artifacts.length}</strong></span>
      </div>
      ${task.error ? `<div class="task-error">${escapeHtml(task.error.message || task.error.code)}</div>` : ""}
    </button>
  `;
}

function updateEdges() {
  const snapshot = state.snapshot;
  if (!snapshot) return;
  const boardRect = elements.flowBoard.getBoundingClientRect();
  const width = Math.max(elements.flowBoard.scrollWidth, boardRect.width);
  const height = Math.max(elements.flowBoard.scrollHeight, boardRect.height);
  elements.edgeLayer.setAttribute("viewBox", `0 0 ${width} ${height}`);
  elements.edgeLayer.setAttribute("width", String(width));
  elements.edgeLayer.setAttribute("height", String(height));
  const paths = [];
  for (const task of snapshot.tasks) {
    const target = elements.flowBoard.querySelector(
      `[data-task-id="${cssEscape(task.task_id)}"]`,
    );
    if (!target) continue;
    const targetRect = target.getBoundingClientRect();
    for (const dependencyId of task.dependencies) {
      const source = elements.flowBoard.querySelector(
        `[data-task-id="${cssEscape(dependencyId)}"]`,
      );
      if (!source) continue;
      const sourceRect = source.getBoundingClientRect();
      const x1 = sourceRect.right - boardRect.left;
      const y1 = sourceRect.top - boardRect.top + sourceRect.height / 2;
      const x2 = targetRect.left - boardRect.left;
      const y2 = targetRect.top - boardRect.top + targetRect.height / 2;
      const bend = Math.max(42, (x2 - x1) * 0.5);
      const active = ["RUNNING", "WAITING_APPROVAL"].includes(task.status);
      paths.push(
        `<path class="edge ${active ? "active" : ""}" d="M ${x1} ${y1} C ${x1 + bend} ${y1}, ${x2 - bend} ${y2}, ${x2} ${y2}" />`,
      );
    }
  }
  elements.edgeLayer.innerHTML = paths.join("");
}

function renderInspector() {
  const snapshot = state.snapshot;
  const task = snapshot?.tasks.find(
    (item) => item.task_id === state.selectedTaskId,
  );
  if (!task) {
    elements.inspector.innerHTML = `
      <div class="inspector-empty">
        <div class="section-label">节点检查器</div>
        <p>点击流程节点查看 Attempt、工具调用、产物和审批记录。</p>
      </div>
    `;
    return;
  }
  const attempts = snapshot.attempts.filter(
    (attempt) => attempt.task_id === task.task_id,
  );
  const tools = snapshot.tools.filter((tool) => tool.task_id === task.task_id);
  const artifacts = snapshot.artifacts.filter(
    (artifact) => artifact.producer_task_id === task.task_id,
  );
  const approvals = snapshot.approvals.filter(
    (approval) => approval.task_id === task.task_id,
  );
  const pendingApproval = approvals.find((approval) => approval.status === "PENDING");
  // 可操作性完全来自服务端：执行 Run 读 /context.task_actions，回放模式一律禁用。
  const actions = taskActionsFor(task.task_id);
  const canRetry = state.replayAt === null && actions.includes("retry");
  const canDecide = state.replayAt === null && actions.includes("approve");
  const showApproval = Boolean(pendingApproval) && (canDecide || state.replayAt !== null);

  elements.inspector.innerHTML = `
    <div class="inspector-header">
      <div class="section-label">节点检查器</div>
      <div class="inspector-title-row">
        <div>
          <div class="inspector-title">${escapeHtml(task.name)}</div>
          <div class="inspector-id">${escapeHtml(task.task_id)}</div>
        </div>
        <span class="status-badge status-${statusClass(task.status)}">${escapeHtml(statusLabel(task.status))}</span>
      </div>
    </div>
    <div class="inspector-body">
      <section class="inspector-section">
        <h3>执行摘要</h3>
        <dl class="definition-list">
          <dt>阶段</dt><dd>${escapeHtml(task.stage_id)}</dd>
          <dt>依赖</dt><dd>${escapeHtml(task.dependencies.join(", ") || "无")}</dd>
          <dt>Attempt</dt><dd>${task.attempt_count}</dd>
          <dt>开始时间</dt><dd>${escapeHtml(formatTime(task.started_at))}</dd>
          <dt>耗时</dt><dd>${escapeHtml(formatDuration(elapsedMs(task.started_at, task.ended_at)))}</dd>
        </dl>
      </section>
      ${showApproval ? approvalPanel(task, pendingApproval, { readOnly: !canDecide }) : ""}
      ${canRetry ? `
        <section class="inspector-section">
          <h3>恢复操作</h3>
          <button class="button button-primary button-wide"
                  data-task-action="retry"
                  data-task-id="${escapeHtml(task.task_id)}">重新创建 Attempt</button>
        </section>
      ` : ""}
      <section class="inspector-section">
        <h3>Attempt 历史</h3>
        ${attempts.length ? attempts.map(attemptCard).join("") : '<div class="list-card-detail">尚未创建 Attempt。</div>'}
      </section>
      <section class="inspector-section">
        <h3>工具调用</h3>
        ${tools.length ? tools.map(toolCard).join("") : '<div class="list-card-detail">没有工具调用记录。</div>'}
      </section>
      <section class="inspector-section">
        <h3>产物与审批</h3>
        ${artifacts.map(artifactCard).join("")}
        ${approvals.map(approvalCard).join("")}
        ${!artifacts.length && !approvals.length ? '<div class="list-card-detail">没有产物或审批记录。</div>' : ""}
      </section>
      ${task.error ? `
        <section class="inspector-section">
          <h3>诊断</h3>
          <div class="list-card">
            <div class="list-card-top"><span>${escapeHtml(task.error.code)}</span></div>
            <div class="list-card-detail">${escapeHtml(task.error.message)}${task.error.retryable ? " · 可重试" : ""}</div>
          </div>
        </section>
      ` : ""}
    </div>
  `;
}

/** 审批证据不在 RunSnapshot 1.0 里（结构冻结），只从 approval.requested 事件负载读取。 */
function approvalEvidence(approvalId) {
  const event = state.events.find(
    (item) => item.type === "approval.requested" && item.payload?.approval_id === approvalId,
  );
  return event ? event.payload : null;
}

function approvalPanel(task, approval, { readOnly = false } = {}) {
  const evidence = approvalEvidence(approval.approval_id);
  const evidenceRows = evidence
    ? `
        <dt>源提交</dt><dd class="mono">${escapeHtml(evidence.source_commit || "—")}</dd>
        <dt>测试记录</dt><dd class="mono">${escapeHtml(evidence.test_report_artifact_id || "—")}</dd>
        <dt>测试摘要</dt><dd class="mono">${escapeHtml(shortHash(evidence.test_report_sha256))}</dd>`
    : `
        <dt>测试证据</dt><dd>事件账本中未找到 approval.requested 负载</dd>`;
  const controls = readOnly
    ? '<div class="list-card-detail">回放模式只读，审批操作已禁用。</div>'
    : `
        <label class="field-label" for="approvalReasonInput">决定理由（必填）</label>
        <textarea id="approvalReasonInput" class="field-input" rows="3" data-approval-reason
                  placeholder="说明依据，例如：测试报告覆盖 T01–T06，构建通过。"></textarea>
        <div class="field-error hidden" data-approval-error></div>
        <div class="approval-actions">
          <button class="button button-primary"
                  data-task-action="approve"
                  data-task-id="${escapeHtml(task.task_id)}">通过</button>
          <button class="button button-danger"
                  data-task-action="reject"
                  data-task-id="${escapeHtml(task.task_id)}">驳回</button>
        </div>`;
  return `
    <section class="inspector-section">
      <h3>人工门禁</h3>
      <div class="approval-box">
        <p>${escapeHtml(approval.reason || "该任务需要人工确认。")}</p>
        <dl class="definition-list approval-facts">
          <dt>审批 ID</dt><dd class="mono">${escapeHtml(approval.approval_id)}</dd>
          <dt>请求时间</dt><dd>${escapeHtml(formatTime(approval.requested_at))}</dd>
          ${evidenceRows}
        </dl>
        ${controls}
      </div>
    </section>
  `;
}

/**
 * `checks/exit_code/usage` 只出现在尝试的终止事件里，快照刻意不含这些执行细节。
 * 失败尝试的事件是 `attempt.failed`（不是 `attempt.finished`），所以四类都要认，
 * 否则「失败的那次尝试」会看起来像没有任何检查记录。
 */
const attemptTerminalEvents = new Set([
  "attempt.finished",
  "attempt.failed",
  "attempt.timed_out",
  "attempt.abandoned",
]);

function attemptDetail(attemptId) {
  let payload = null;
  for (const item of state.events) {
    if (item.attempt_id === attemptId && attemptTerminalEvents.has(item.type)) {
      payload = item.payload;
    }
  }
  return payload;
}

function attemptCard(attempt) {
  const detail = attemptDetail(attempt.attempt_id);
  const checks = Array.isArray(detail?.checks) ? detail.checks : [];
  const facts = [];
  if (detail?.exit_code !== undefined && detail?.exit_code !== null) {
    facts.push(`exit ${detail.exit_code}`);
  }
  if (detail?.usage && typeof detail.usage === "object") {
    const usage = Object.entries(detail.usage)
      .map(([key, value]) => `${key}=${value}`)
      .join(" ");
    if (usage) facts.push(usage);
  }
  const checkRows = checks
    .map(
      (check) => `
      <div class="check-row ${check.exit_code === 0 ? "check-pass" : "check-fail"}">
        <span class="mono">${escapeHtml(check.check_id)}</span>
        <span>exit ${escapeHtml(String(check.exit_code))}</span>
        <span>${escapeHtml(formatDuration(check.duration_ms || 0))}</span>
      </div>`,
    )
    .join("");
  return `
    <div class="list-card">
      <div class="list-card-top">
        <span>Attempt ${attempt.attempt_no}</span>
        <span class="status-badge status-${statusClass(attempt.status)}">${escapeHtml(statusLabel(attempt.status))}</span>
      </div>
      <div class="list-card-detail">
        ${escapeHtml(attempt.attempt_id)} · ${escapeHtml(formatDuration(attempt.duration_ms || 0))}
        ${attempt.ended_at ? ` · 结束 ${escapeHtml(formatTime(attempt.ended_at))}` : ""}
        ${facts.length ? `<br>${escapeHtml(facts.join(" · "))}` : ""}
        ${attempt.error ? `<br>${escapeHtml(attempt.error.code)}: ${escapeHtml(attempt.error.message)}${attempt.error.retryable ? " · 可重试" : " · 不可重试"}` : ""}
      </div>
      ${checkRows ? `<div class="check-list">${checkRows}</div>` : ""}
    </div>
  `;
}

function toolCard(tool) {
  return `
    <div class="list-card">
      <div class="list-card-top">
        <span>${escapeHtml(tool.tool_name)}</span>
        <span class="status-badge status-${statusClass(tool.status)}">${escapeHtml(statusLabel(tool.status))}</span>
      </div>
      <div class="list-card-detail">
        ${escapeHtml(tool.tool_call_id)}${tool.duration_ms !== undefined ? ` · ${escapeHtml(formatDuration(tool.duration_ms))}` : ""}
      </div>
    </div>
  `;
}

function artifactCard(artifact) {
  const valid = artifact.validation_status === "VALID";
  return `
    <div class="list-card">
      <div class="list-card-top">
        <span>${escapeHtml(artifact.deliverable_id)}</span>
        <span class="status-badge status-${valid ? "succeeded" : "pending"}">${escapeHtml(statusLabel(artifact.validation_status))}</span>
      </div>
      <div class="list-card-detail">${escapeHtml(artifact.artifact_id)}<br>${escapeHtml(shortHash(artifact.content_hash))}</div>
      ${valid ? `
        <button class="text-button artifact-link" data-artifact-id="${escapeHtml(artifact.artifact_id)}">
          下载并复算 SHA-256
        </button>` : ""}
    </div>
  `;
}

function approvalCard(approval) {
  return `
    <div class="list-card">
      <div class="list-card-top">
        <span>审批 ${escapeHtml(approval.approval_id)}</span>
        <span class="status-badge status-${statusClass(approval.status)}">${escapeHtml(statusLabel(approval.status))}</span>
      </div>
      <div class="list-card-detail">${escapeHtml(approval.reason || "无备注")}${approval.resolved_by ? ` · ${escapeHtml(approval.resolved_by)}` : ""}</div>
    </div>
  `;
}

async function createRun() {
  const button = elements.createRunButton;
  button.disabled = true;
  try {
    updateScenarioAvailability();
    const snapshot = await api("/api/v1/runs", {
      method: "POST",
      body: JSON.stringify({
        profile_id: elements.profileSelect.value,
        scenario: elements.scenarioSelect.value,
      }),
    });
    await refreshRuns({ selectId: snapshot.run.id });
    showToast(`已创建 ${shortRunId(snapshot.run.id)}`);
  } finally {
    button.disabled = false;
  }
}

async function performRunAction(action) {
  if (!state.selectedRunId) return;
  if (state.replayAt !== null) {
    showToast("回放模式为只读，操作已禁用", true);
    return;
  }
  if (action === "cancel" && !window.confirm("确定取消当前 Run？")) return;
  await runCommand({
    kind: "run",
    action,
    reason: `UI ${action}`,
    successMessage: `操作已提交：${action}`,
  });
}

const taskActionLabels = {
  retry: "已请求重新尝试",
  approve: "审批已通过",
  reject: "审批已驳回",
};

async function performTaskAction(taskId, action, reason) {
  if (!state.selectedRunId) return;
  if (state.replayAt !== null) {
    showToast("回放模式为只读，操作已禁用", true);
    return;
  }
  const approval = state.snapshot?.approvals.find(
    (item) => item.task_id === taskId && item.status === "PENDING",
  );
  await runCommand({
    kind: "task",
    taskId,
    action,
    reason,
    approvalId: approval?.approval_id,
    successMessage: taskActionLabels[action],
  });
}

/**
 * 审批理由必填：理由留在页面上（内联错误提示），不使用浏览器 prompt，
 * 这样 400 INVALID_REQUEST 与 409 都能在同一处呈现。
 */
async function submitTaskAction(button) {
  const taskId = button.dataset.taskId;
  const action = button.dataset.taskAction;
  if (["approve", "reject"].includes(action)) {
    const field = elements.inspector.querySelector("[data-approval-reason]");
    const reason = (field?.value || "").trim();
    if (!reason) {
      showApprovalError("必须填写理由后才能提交审批决定。");
      field?.focus();
      return;
    }
    clearApprovalError();
    await performTaskAction(taskId, action, reason);
    return;
  }
  await performTaskAction(taskId, action, `UI ${action}`);
}

function showApprovalError(message) {
  const slot = elements.inspector.querySelector("[data-approval-error]");
  if (!slot) {
    showToast(message, true);
    return;
  }
  slot.textContent = message;
  slot.classList.remove("hidden");
}

function clearApprovalError() {
  const slot = elements.inspector.querySelector("[data-approval-error]");
  if (!slot) return;
  slot.textContent = "";
  slot.classList.add("hidden");
}

async function refreshSnapshot() {
  if (!state.selectedRunId) return;
  try {
    const snapshot = await api(
      `/api/v1/runs/${encodeURIComponent(state.selectedRunId)}`,
    );
    state.liveSnapshot = snapshot;
    state.currentSeq = snapshot.run.snapshot_seq;
    await loadContext();
    if (state.replayAt === null) {
      state.snapshot = snapshot;
      renderAll();
    }
    renderRuns();
    if (terminalStatuses.has(snapshot.run.status)) {
      closeStream();
      stopPolling();
      setStreamState("closed", "已结束");
    }
  } catch (error) {
    handleError(error);
  }
}

function scheduleRefresh(delay = 160) {
  window.clearTimeout(state.refreshTimer);
  state.refreshTimer = window.setTimeout(async () => {
    await refreshSnapshot();
    await loadEvents();
    if (state.activeTab === "postmortem") await loadPostmortem();
  }, delay);
}

function connectStream() {
  closeStream();
  if (!state.selectedRunId) return;
  if (terminalStatuses.has(state.snapshot?.run.status)) {
    setStreamState("closed", "已结束");
    return;
  }
  setStreamState("running", "正在连接");
  const source = new EventSource(
    `/api/v1/runs/${encodeURIComponent(state.selectedRunId)}/stream?after_seq=${state.currentSeq}`,
  );
  state.eventSource = source;
  source.onopen = () => {
    setStreamState("running", "实时连接");
  };
  source.addEventListener("run-event", (event) => {
    try {
      const payload = JSON.parse(event.data);
      const previous = state.currentSeq;
      const gap = Number.isInteger(payload.seq) && payload.seq > previous + 1;
      state.currentSeq = Math.max(state.currentSeq, payload.seq);
      if (gap) backfillGap(previous);
      if (state.replayAt === null) {
        scheduleRefresh(100);
      } else {
        refreshLiveSnapshotOnly();
      }
    } catch (error) {
      console.error(error);
    }
  });
  // 服务端只在终态发 stream-end；收到即停止轮询，游标停在最后一条事件。
  source.addEventListener("stream-end", () => {
    closeStream();
    stopPolling();
    setStreamState("closed", "已结束");
    scheduleRefresh(60);
  });
  source.onerror = () => {
    if (source.readyState === EventSource.CLOSED) {
      closeStream();
      setStreamState("closed", "连接已结束");
    } else {
      setStreamState("degraded", "已降级，正在重连");
      startPolling();
    }
  };
}

/**
 * 附录 B 的游标连续性：SSE 只推新事件，若 seq 跳号说明本端漏收，
 * 先按 after_seq 补齐事件再重取快照，避免时间线与快照错位。
 */
async function backfillGap(fromSeq) {
  if (!state.selectedRunId || state.gapBackfillSeq === fromSeq) return;
  state.gapBackfillSeq = fromSeq;
  try {
    const data = await api(
      `/api/v1/runs/${encodeId(state.selectedRunId)}/events?after_seq=${fromSeq}&limit=500`,
    );
    const fetched = data.events || [];
    if (fetched.length) {
      const known = new Set(state.events.map((item) => item.seq));
      state.events = state.events
        .concat(fetched.filter((item) => !known.has(item.seq)))
        .sort((left, right) => left.seq - right.seq);
      renderTimeline();
      renderInspector();
      showToast(`已补齐 ${fetched.length} 条缺失事件`);
    }
    await refreshSnapshot();
  } catch (error) {
    console.error(error);
  } finally {
    state.gapBackfillSeq = null;
  }
}

async function refreshLiveSnapshotOnly() {
  if (!state.selectedRunId) return;
  try {
    state.liveSnapshot = await api(
      `/api/v1/runs/${encodeURIComponent(state.selectedRunId)}`,
    );
    state.currentSeq = state.liveSnapshot.run.snapshot_seq;
    elements.replayRange.max = String(state.liveSnapshot.run.snapshot_seq);
    await loadContext();
  } catch (error) {
    console.error(error);
  }
}

function closeStream() {
  if (state.eventSource) {
    state.eventSource.close();
    state.eventSource = null;
  }
}

function startPolling() {
  if (state.pollTimer) return;
  state.pollTimer = window.setInterval(async () => {
    await refreshSnapshot();
    if (state.activeTab === "timeline") await loadEvents();
  }, 1400);
}

function stopPolling() {
  if (state.pollTimer) {
    window.clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

function setStreamState(kind, label) {
  state.streamState = kind;
  elements.streamState.className = `stream-state ${kind}`;
  elements.streamState.innerHTML = `<span class="connection-dot"></span><span>${escapeHtml(label)}</span>`;
}

async function loadEvents(force = false) {
  if (!state.selectedRunId) return;
  if (!force && state.events.length && state.events.at(-1)?.seq === state.currentSeq) {
    renderTimeline();
    renderInspector();
    return;
  }
  const data = await api(
    `/api/v1/runs/${encodeURIComponent(state.selectedRunId)}/events?after_seq=0&limit=5000`,
  );
  state.events = data.events || [];
  renderTimeline();
  renderInspector();
}

function renderTimeline() {
  const events = state.events.slice().reverse();
  if (!events.length) {
    elements.eventTimeline.innerHTML =
      '<div class="inspector-empty">该 Run 尚无事件。</div>';
    return;
  }
  elements.eventTimeline.innerHTML = events
    .map((event) => {
      const payload = Object.keys(event.payload || {}).length
        ? `<div class="event-payload">${escapeHtml(JSON.stringify(event.payload, null, 2))}</div>`
        : "";
      return `
        <article class="event-item severity-${escapeHtml(event.severity)}${state.highlightEventIds.has(event.event_id) ? " highlighted" : ""}" data-event-id="${escapeHtml(event.event_id)}" data-seq="${event.seq}">
          <div class="event-seq">#${event.seq}</div>
          <div class="event-rail"></div>
          <div class="event-body">
            <div class="event-type">${escapeHtml(event.type)}</div>
            <div class="event-context">
              <span>${escapeHtml(formatTime(event.occurred_at))}</span>
              <span>${escapeHtml(event.actor.kind)}:${escapeHtml(event.actor.id)}</span>
              ${event.task_id ? `<span>${escapeHtml(event.task_id)}</span>` : ""}
              ${state.highlightEventIds.has(event.event_id) ? '<span class="event-mark">证据</span>' : ""}
            </div>
            ${payload}
          </div>
        </article>
      `;
    })
    .join("");
  updateReplayControls();
}

function updateReplayControls() {
  const maxSeq = state.liveSnapshot?.run.snapshot_seq || state.currentSeq || 1;
  elements.replayRange.max = String(Math.max(1, maxSeq));
  const current = state.replayAt ?? maxSeq;
  elements.replayRange.value = String(Math.max(1, current));
  elements.replayRangeLabel.textContent = `seq ${elements.replayRange.value}`;
  elements.replayBanner.classList.toggle("hidden", state.replayAt === null);
  if (state.replayAt !== null) {
    elements.replaySeq.textContent = `seq ${state.replayAt}`;
  }
}

async function loadReplay(seq) {
  if (!state.selectedRunId) return;
  const snapshot = await api(
    `/api/v1/runs/${encodeURIComponent(state.selectedRunId)}?at_seq=${seq}`,
  );
  state.replayAt = seq;
  state.snapshot = snapshot;
  renderHeader();
  renderMetrics();
  renderFlow();
  updateReplayControls();
  showToast(`已重建 seq ${seq} 的历史快照`);
}

async function exitReplay() {
  if (!state.selectedRunId) return;
  state.replayAt = null;
  await refreshSnapshot();
  await loadEvents(true);
  renderAll();
}

function switchTab(tab) {
  state.activeTab = tab;
  document.querySelectorAll(".tab").forEach((button) => {
    button.classList.toggle("active", button.dataset.tab === tab);
  });
  elements.overviewPanel.classList.toggle("active", tab === "overview");
  elements.timelinePanel.classList.toggle("active", tab === "timeline");
  elements.postmortemPanel.classList.toggle("active", tab === "postmortem");
  if (tab === "timeline") {
    loadEvents(true).catch(handleError);
  } else if (tab === "postmortem") {
    loadPostmortem().catch(handleError);
  } else {
    requestAnimationFrame(updateEdges);
  }
  syncLocation();
}

function syncLocation() {
  const params = new URLSearchParams();
  if (state.selectedRunId) params.set("run", state.selectedRunId);
  if (state.activeTab !== "overview") params.set("tab", state.activeTab);
  if (state.selectedTaskId) params.set("task", state.selectedTaskId);
  const query = params.toString();
  // 必须保留 hash：项目页路由是 `#/workspace/...`，丢掉它会把项目页顶掉。
  window.history.replaceState(
    null,
    "",
    (query ? `?${query}` : window.location.pathname) + window.location.hash,
  );
}

/** 当前是否停留在项目页（`#/workspace/...`）；此时运行视图不抢着选 Run。 */
function onWorkspaceRoute() {
  return window.location.hash.startsWith("#/workspace/");
}

async function loadPostmortem() {
  if (!state.selectedRunId) {
    elements.postmortemContent.innerHTML = `
      <div class="panel-card empty-state">
        <div class="empty-icon">◇</div>
        <h2>选择一条 Run 查看复盘</h2>
        <p>复盘报告由事件账本计算得出，不会重新执行副作用。</p>
      </div>
    `;
    return;
  }
  const report = await api(
    `/api/v1/runs/${encodeURIComponent(state.selectedRunId)}/report`,
  );
  state.report = report;
  elements.postmortemContent.innerHTML = renderReport(report);
}

function renderReport(report) {
  const actual = report.actual;
  const metrics = report.metrics;
  const mode = modeInfo(selectedSummary());
  const slowest = report.tasks
    .slice()
    .sort((left, right) => (right.duration_ms || 0) - (left.duration_ms || 0))[0];
  const failedTask = report.tasks.find((task) => task.status === "FAILED");
  const approvalDecision = (report.decisions || [])[0];
  const profile = state.profiles.find(
    (item) => item.id === state.liveSnapshot?.run.profile_id,
  );
  return `
    <div class="report-hero">
      <div>
        <div class="section-label">Postmortem / Event-derived</div>
        <h2>${escapeHtml(profile?.display_name || state.liveSnapshot?.run.profile_id || "Workflow Run")}
          <span class="mode-badge ${mode.className}">${escapeHtml(mode.text)}</span>
        </h2>
        <p>${escapeHtml(report.run_id)} · ${report.event_range.count} 条事件 · seq ${report.event_range.first_seq}–${report.event_range.last_seq}
          ${report.profile?.version ? ` · Profile ${escapeHtml(report.profile.version)}` : ""}</p>
      </div>
      <div class="report-hero-actions">
        <button class="button button-secondary" data-export-report>导出 JSON</button>
        <button class="button button-secondary" data-export-markdown>导出 Markdown</button>
        <a class="button button-secondary"
           href="/api/v1/runs/${encodeURIComponent(report.run_id)}/export?format=zip"
           download title="事件、快照、报告、产物谱系与清单（含 SHA-256）">导出证据包</a>
      </div>
    </div>
    <div class="report-grid">
      <article class="report-card">
        <h3>执行结果</h3>
        ${reportStat("最终状态", statusLabel(actual.status))}
        ${reportStatValue("总耗时", formatDuration(actual.duration_ms), "",
          "Run 从 started_at 到 ended_at 的墙钟时长")}
        ${reportStat("任务完成", `${actual.completed}/${actual.task_count}`)}
        ${reportStatValue("失败任务", String(actual.failed),
          failedTask ? jumpLink("task", failedTask.task_id, failedTask.task_id) : "",
          "点击任务 ID 查看该任务的 Attempt 与诊断")}
        ${reportStat("重试次数", actual.retried)}
        ${reportStatValue("人工介入", String(actual.human_interventions),
          approvalDecision
            ? jumpLink("events", JSON.stringify(approvalDecision.evidence_event_ids || []), "审批事件")
            : "",
          "跳转到时间线并高亮该审批的全部证据事件")}
      </article>
      <article class="report-card">
        <h3>观测指标</h3>
        ${reportStatValue("执行耗时", formatDuration(metrics.execution_ms),
          slowest ? jumpLink("task", slowest.task_id, `最慢 ${slowest.task_id}`) : "",
          "按 Attempt 累计耗时定位最慢任务")}
        ${reportStatValue("排队等待", formatDuration(metrics.queue_wait_ms), "", "任务开始前等待依赖完成的时间")}
        ${reportStatValue("审批等待", formatDuration(metrics.approval_wait_ms),
          approvalDecision ? jumpLink("task", approvalDecision.task_id, approvalDecision.task_id) : "",
          "点击任务 ID 回到该审批对应的任务")}
        ${reportStat("Token 输入", metrics.token_input)}
        ${reportStat("Token 输出", metrics.token_output)}
        ${reportStat("预估成本", metrics.estimated_cost === null ? "未知" : metrics.estimated_cost)}
      </article>
      <article class="report-card">
        <h3>执行参数</h3>
        ${reportStat("Profile", `${report.profile?.id || "—"} · ${report.profile?.version || "—"}`)}
        ${reportStat("Profile Hash", shortHash(report.profile?.hash))}
        ${reportStat("max_concurrency", report.execution?.max_concurrency ?? "—")}
        ${reportStat("max_attempts", report.execution?.max_attempts ?? "—")}
        ${reportStat("审批门禁", report.execution?.approval_required === null || report.execution?.approval_required === undefined
          ? "未知"
          : report.execution.approval_required ? "需要" : "不需要")}
        ${reportStat("Agent 启动额度", report.execution?.max_agent_launches ?? "—")}
      </article>
    </div>
    <div class="report-grid report-grid-wide">
      <article class="report-card">
        <h3>关键路径</h3>
        <div class="critical-path">
          ${report.critical_path
            .map((taskId) => jumpLink("task", taskId, taskId, "path-node"))
            .join('<span class="path-arrow">→</span>')}
        </div>
        <p class="report-hint">按 Attempt 累计耗时取最长链；耗时并列时取更深的链。</p>
      </article>
      <article class="report-card">
        <h3>计划版本</h3>
        ${reportStat("PlanRevision", report.plan.revision_id)}
        ${reportStat("Plan Hash", shortHash(report.plan.hash))}
        ${reportStat("生成时间", formatTime(report.generated_at))}
        ${reportStat("事件区间", `seq ${report.event_range.first_seq}–${report.event_range.last_seq}`)}
      </article>
    </div>
    <article class="report-card">
      <h3>任务明细</h3>
      ${reportTaskTable(report.tasks)}
    </article>
    <div class="report-grid report-grid-wide">
      <article class="report-card">
        <h3>人工决策</h3>
        ${reportDecisionTable(report.decisions || [])}
      </article>
      <article class="report-card">
        <h3>阻断与失败</h3>
        ${reportBlockTable(report.blocks || [])}
      </article>
    </div>
    <article class="report-card">
      <h3>交付清单（VALID 产物）</h3>
      ${deliveryList()}
    </article>
    <article class="report-card">
      <h3>产物谱系</h3>
      ${
        report.artifact_lineage.length
          ? report.artifact_lineage
              .map(
                (artifact) => `
                  <div class="report-stat">
                    <span>${jumpLink("task", artifact.producer_task_id, artifact.producer_task_id)}
                      → ${escapeHtml(artifact.artifact_id)}</span>
                    <strong class="mono">${escapeHtml(shortHash(artifact.content_hash))}</strong>
                  </div>
                `,
              )
              .join("")
          : '<div class="list-card-detail">该 Run 没有产物。</div>'
      }
    </article>
    <article class="report-card">
      <h3>发现与优化建议</h3>
      ${report.findings
        .map(
          (finding) => `
            <div class="finding">
              <div class="finding-top">
                <span>${escapeHtml(finding.id)}</span>
                <span class="status-badge status-${finding.severity === "critical" ? "failed" : finding.severity === "warning" ? "waiting_approval" : "running"}">${escapeHtml(finding.severity)}</span>
                ${
                  finding.evidence_event_ids?.length
                    ? jumpLink("events", JSON.stringify(finding.evidence_event_ids), "高亮证据")
                    : ""
                }
              </div>
              <p>${escapeHtml(finding.summary)}</p>
              <p><strong>行动：</strong>${escapeHtml(finding.action)}</p>
            </div>
          `,
        )
        .join("")}
    </article>
    ${renderCompareSection(report)}
  `;
}

function reportStat(label, value) {
  return `<div class="report-stat"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong></div>`;
}

function reportStatValue(label, value, action, hint = "") {
  return `
    <div class="report-stat" ${hint ? `title="${escapeHtml(hint)}"` : ""}>
      <span>${escapeHtml(label)}</span>
      <strong>${escapeHtml(value)}</strong>
      ${action ? `<div class="report-stat-action">${action}</div>` : ""}
    </div>
  `;
}

function jumpLink(kind, value, label, extraClass = "") {
  const className = `text-button report-jump${extraClass ? ` ${extraClass}` : ""}`;
  return `<button type="button" class="${className}" data-report-jump="${kind}" data-jump-value="${escapeHtml(String(value))}">${escapeHtml(label)}</button>`;
}

function reportTaskTable(tasks) {
  if (!tasks.length) return '<div class="list-card-detail">没有任务记录。</div>';
  return `
    <table class="report-table">
      <thead>
        <tr><th>任务</th><th>名称</th><th>阶段</th><th>状态</th><th>Attempt</th><th>执行耗时</th></tr>
      </thead>
      <tbody>
        ${tasks
          .map(
            (task) => `
          <tr class="${task.task_id === state.selectedTaskId ? "row-active" : ""}">
            <td>${jumpLink("task", task.task_id, task.task_id)}</td>
            <td>${escapeHtml(task.name)}</td>
            <td>${escapeHtml(task.stage_id)}</td>
            <td><span class="status-badge status-${statusClass(task.status)}">${escapeHtml(statusLabel(task.status))}</span></td>
            <td>${escapeHtml(String(task.attempt_count))}</td>
            <td>${escapeHtml(formatDuration(task.duration_ms))}</td>
          </tr>`,
          )
          .join("")}
      </tbody>
    </table>
  `;
}

function reportDecisionTable(decisions) {
  if (!decisions.length) return '<div class="list-card-detail">该 Run 没有人工决策。</div>';
  return `
    <table class="report-table">
      <thead>
        <tr><th>审批</th><th>任务</th><th>结论</th><th>等待</th><th>理由</th><th>证据</th></tr>
      </thead>
      <tbody>
        ${decisions
          .map(
            (decision) => `
          <tr>
            <td class="mono">${escapeHtml(decision.approval_id)}</td>
            <td>${jumpLink("task", decision.task_id, decision.task_id)}</td>
            <td><span class="status-badge status-${statusClass(decision.status)}">${escapeHtml(statusLabel(decision.status))}</span></td>
            <td>${decision.waited_ms === null ? "—" : escapeHtml(formatDuration(decision.waited_ms))}</td>
            <td>${escapeHtml(decision.reason || "—")}</td>
            <td>${jumpLink("events", JSON.stringify(decision.evidence_event_ids || []), "高亮")}</td>
          </tr>`,
          )
          .join("")}
      </tbody>
    </table>
  `;
}

function reportBlockTable(blocks) {
  if (!blocks.length) return '<div class="list-card-detail">没有阻断或失败。</div>';
  return `
    <table class="report-table">
      <thead>
        <tr><th>范围</th><th>任务</th><th>错误码</th><th>可重试</th><th>说明</th><th>证据</th></tr>
      </thead>
      <tbody>
        ${blocks
          .map(
            (block) => `
          <tr>
            <td>${escapeHtml(block.scope === "run" ? "运行级" : "任务级")}</td>
            <td>${block.task_id ? jumpLink("task", block.task_id, block.task_id) : "—"}</td>
            <td class="mono">${escapeHtml(block.code)}</td>
            <td>${block.retryable ? "是" : "否"}</td>
            <td>${escapeHtml(block.message)}</td>
            <td>${jumpLink("events", JSON.stringify(block.evidence_event_ids || []), "高亮")}</td>
          </tr>`,
          )
          .join("")}
      </tbody>
    </table>
  `;
}

/** F3-b/F3-c：交付清单按快照的 VALID 产物列，点击即下载并复算摘要。 */
function deliveryList() {
  const artifacts = (state.snapshot?.artifacts || []).filter(
    (artifact) => artifact.validation_status === "VALID",
  );
  if (!artifacts.length) {
    return '<div class="list-card-detail">该 Run 没有校验通过的产物（仅 VALID 可交付）。</div>';
  }
  return `
    <table class="report-table">
      <thead>
        <tr><th>交付物</th><th>生产任务</th><th>产物</th><th>摘要</th><th>校验记录</th><th>复算</th><th></th></tr>
      </thead>
      <tbody>
        ${artifacts
          .map((artifact) => {
            const testRecord = testRecordFor(artifact.producer_task_id);
            return `
            <tr>
              <td>${escapeHtml(artifact.deliverable_id)}</td>
              <td>${jumpLink("task", artifact.producer_task_id, artifact.producer_task_id)}</td>
              <td class="mono">${escapeHtml(artifact.artifact_id)}</td>
              <td class="mono">${escapeHtml(shortHash(artifact.content_hash))}</td>
              <td class="mono">${testRecord ? escapeHtml(testRecord) : "—"}</td>
              <td class="artifact-check" data-artifact-result="${escapeHtml(artifact.artifact_id)}">未校验</td>
              <td><button type="button" class="text-button" data-artifact-id="${escapeHtml(artifact.artifact_id)}">下载并复算</button></td>
            </tr>`;
          })
          .join("")}
      </tbody>
    </table>
  `;
}

/** 审批任务的生产产物对应哪些测试记录：证据来自 approval.requested 事件负载。 */
function testRecordFor(taskId) {
  const event = state.events.find(
    (item) => item.type === "approval.requested" && item.task_id === taskId,
  );
  return event?.payload?.test_report_artifact_id || null;
}

/* ------------------------------------------------- F3-d 双 Run 并列对比 */

function renderCompareSection(report) {
  const options = state.runs
    .filter((run) => run.id !== report.run_id)
    .map(
      (run) =>
        `<option value="${escapeHtml(run.id)}" ${run.id === state.compareRunId ? "selected" : ""}>${escapeHtml(shortRunId(run.id))} · ${escapeHtml(statusLabel(run.status))}${run.source === "execution" ? ` · ${run.mode || "—"}` : " · 演示"}</option>`,
    )
    .join("");
  if (!options) {
    return `
      <article class="report-card">
        <h3>双 Run 对比</h3>
        <div class="list-card-detail">当前只有一个 Run，暂无可对比对象。启动第二条 Run（不同 plan 或 mode）后再回到这里。</div>
      </article>
    `;
  }
  return `
    <article class="report-card">
      <div class="report-compare-head">
        <h3>双 Run 对比</h3>
        <select data-compare-select>
          <option value="">选择对比 Run…</option>
          ${options}
        </select>
      </div>
      ${state.compareReport ? renderCompareTable(report, state.compareReport) : '<div class="list-card-detail">选择另一条 Run 并排比较 profile / execution / metrics / decisions / blocks。</div>'}
    </article>
  `;
}

function renderCompareTable(left, right) {
  const rows = [];
  const push = (label, leftValue, rightValue) => {
    const same = String(leftValue) === String(rightValue);
    rows.push(
      `<tr class="${same ? "" : "row-diff"}">
        <td>${escapeHtml(label)}</td>
        <td>${escapeHtml(String(leftValue ?? "—"))}</td>
        <td>${escapeHtml(String(rightValue ?? "—"))}</td>
        <td>${same ? "一致" : "差异"}</td>
      </tr>`,
    );
  };
  push("Profile", `${left.profile?.id} ${left.profile?.version}`, `${right.profile?.id} ${right.profile?.version}`);
  push("Plan", left.plan?.revision_id, right.plan?.revision_id);
  push("模式", left.mode || "演示", right.mode || "演示");
  push("max_concurrency", left.execution?.max_concurrency, right.execution?.max_concurrency);
  push("max_attempts", left.execution?.max_attempts, right.execution?.max_attempts);
  push("审批门禁", left.execution?.approval_required, right.execution?.approval_required);
  push("最终状态", left.actual?.status, right.actual?.status);
  push("总耗时", formatDuration(left.actual?.duration_ms || 0), formatDuration(right.actual?.duration_ms || 0));
  push("执行耗时", formatDuration(left.metrics?.execution_ms || 0), formatDuration(right.metrics?.execution_ms || 0));
  push("审批等待", formatDuration(left.metrics?.approval_wait_ms || 0), formatDuration(right.metrics?.approval_wait_ms || 0));
  push("重试次数", left.actual?.retried, right.actual?.retried);
  push("人工介入", left.actual?.human_interventions, right.actual?.human_interventions);
  push("决策", summarizeDecisions(left.decisions), summarizeDecisions(right.decisions));
  push("阻断", summarizeBlocks(left.blocks), summarizeBlocks(right.blocks));
  push("关键路径", (left.critical_path || []).join("→"), (right.critical_path || []).join("→"));
  return `
    <table class="report-table compare-table">
      <thead>
        <tr>
          <th>维度</th>
          <th>${escapeHtml(shortRunId(left.run_id))}</th>
          <th>${escapeHtml(shortRunId(right.run_id))}</th>
          <th>结论</th>
        </tr>
      </thead>
      <tbody>${rows.join("")}</tbody>
    </table>
    <p class="report-hint">同一事件账本口径计算两份报告，差异来自配置（profile/execution）与执行事实，不是前端推断。</p>
  `;
}

function summarizeDecisions(decisions) {
  if (!decisions || !decisions.length) return "无";
  return decisions.map((item) => `${item.task_id}:${item.status}`).join(", ");
}

function summarizeBlocks(blocks) {
  if (!blocks || !blocks.length) return "无";
  return blocks.map((item) => `${item.task_id || "run"}:${item.code}`).join(", ");
}

async function loadCompareReport(runId) {
  state.compareRunId = runId || null;
  state.compareReport = null;
  if (runId) {
    state.compareReport = await api(`/api/v1/runs/${encodeId(runId)}/report`);
  }
  if (state.report) elements.postmortemContent.innerHTML = renderReport(state.report);
}

/* -------------------------------------------------- F3-a 报告 → 任务/事件跳转 */

function jumpToTask(taskId) {
  if (!taskId) return;
  state.selectedTaskId = taskId;
  state.highlightEventIds = new Set(
    state.events.filter((event) => event.task_id === taskId).map((event) => event.event_id),
  );
  switchTab("overview");
  renderFlow();
  renderInspector();
  elements.inspector.scrollIntoView({ behavior: "smooth", block: "start" });
}

function highlightEvents(eventIds) {
  state.highlightEventIds = new Set(eventIds || []);
  switchTab("timeline");
  renderTimeline();
  const first = elements.eventTimeline.querySelector(".event-item.highlighted");
  first?.scrollIntoView({ behavior: "smooth", block: "center" });
  if (!state.highlightEventIds.size) showToast("该条目没有关联证据事件", true);
}

async function exportReportMarkdown() {
  if (!state.selectedRunId) return;
  const response = await fetch(
    `/api/v1/runs/${encodeId(state.selectedRunId)}/report?format=md`,
  );
  if (!response.ok) {
    throw new ApiError(`Markdown 导出失败（HTTP ${response.status}）`, {
      code: `HTTP_${response.status}`,
      status: response.status,
    });
  }
  const text = await response.text();
  const blob = new Blob([text], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `${state.selectedRunId}-postmortem.md`;
  anchor.click();
  URL.revokeObjectURL(url);
}

function exportReport() {
  if (!state.report) return;
  const blob = new Blob([`${JSON.stringify(state.report, null, 2)}\n`], {
    type: "application/json;charset=utf-8",
  });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `${state.report.run_id}-postmortem.json`;
  anchor.click();
  URL.revokeObjectURL(url);
}

function stripHashPrefix(hash) {
  return String(hash || "").replace(/^sha256:/, "");
}

async function sha256Hex(buffer) {
  if (!window.crypto?.subtle) return null;
  const digest = await window.crypto.subtle.digest("SHA-256", buffer);
  return Array.from(new Uint8Array(digest))
    .map((byte) => byte.toString(16).padStart(2, "0"))
    .join("");
}

/**
 * 附录 5.6 下载约定：取回字节 → 浏览器用 crypto.subtle 复算 SHA-256
 * → 与快照 artifacts[].content_hash 比对，不一致标红并拒绝静默覆盖。
 */
async function fetchArtifact(artifactId) {
  const artifact = state.snapshot?.artifacts.find(
    (item) => item.artifact_id === artifactId,
  );
  const response = await fetch(
    `/api/v1/runs/${encodeId(state.selectedRunId)}/artifacts/${encodeId(artifactId)}`,
  );
  if (!response.ok) {
    let detail = {};
    try {
      detail = (await response.json()).error || {};
    } catch (error) {
      detail = {};
    }
    throw new ApiError(detail.message || `产物下载失败（HTTP ${response.status}）`, {
      code: detail.code || `HTTP_${response.status}`,
      retryable: detail.retryable === true,
      path: detail.path || null,
      status: response.status,
    });
  }
  const buffer = await response.arrayBuffer();
  const actual = await sha256Hex(buffer);
  const expected = stripHashPrefix(artifact?.content_hash);
  const verified = Boolean(actual && expected && actual === expected);
  return { artifact, buffer, actual, expected, verified };
}

async function downloadArtifact(artifactId) {
  if (!state.selectedRunId) return;
  const result = await fetchArtifact(artifactId);
  const slot = Array.from(document.querySelectorAll("[data-artifact-result]")).find(
    (node) => node.dataset.artifactResult === artifactId,
  );
  if (slot) {
    slot.className = result.verified ? "artifact-check ok" : "artifact-check fail";
    slot.textContent = result.verified
      ? `复算一致 ${shortHash(result.actual)}`
      : result.expected
        ? `不一致：期望 ${shortHash(result.expected)}`
        : "无 content_hash 可比对";
  }
  if (!result.verified) {
    showToast(
      result.expected
        ? `摘要不一致：快照 ${shortHash(result.expected)}，复算 ${shortHash(result.actual || "不可用")}`
        : "快照中没有可比对的 content_hash，无法验证摘要",
      true,
    );
  } else {
    showToast(`摘要校验通过：${shortHash(result.actual)}`);
  }
  const filename =
    result.artifact?.filename ||
    `${artifactId.replace(/[^A-Za-z0-9_-]/g, "_")}.bin`;
  const blob = new Blob([result.buffer], { type: "application/octet-stream" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  URL.revokeObjectURL(url);
}

function handleError(error) {
  console.error(error);
  const retryable = error instanceof ApiError && error.retryable ? "（可重试）" : "";
  showToast(`${error.message || String(error)}${retryable}`, true);
}

function showToast(message, isError = false) {
  elements.toast.textContent = message;
  elements.toast.classList.toggle("error", isError);
  elements.toast.classList.add("visible");
  window.clearTimeout(showToast.timer);
  showToast.timer = window.setTimeout(() => {
    elements.toast.classList.remove("visible");
  }, 2800);
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (character) => {
    return {
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[character];
  });
}

function cssEscape(value) {
  if (window.CSS?.escape) return CSS.escape(value);
  return String(value).replace(/[^a-zA-Z0-9_-]/g, "\\$&");
}

function statusClass(status) {
  return String(status || "neutral").toLowerCase();
}

function statusLabel(status) {
  return statusLabels[status] || status;
}

function shortRunId(runId) {
  if (!runId) return "—";
  const parts = String(runId).split("_");
  return parts.length > 1 ? `Run ${parts.at(-1)}` : runId;
}

function shortHash(hash) {
  if (!hash) return "—";
  return `${String(hash).slice(0, 18)}…`;
}

function formatTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).format(date);
}

function elapsedMs(startedAt, endedAt) {
  if (!startedAt) return 0;
  const start = new Date(startedAt).getTime();
  const end = endedAt ? new Date(endedAt).getTime() : Date.now();
  if (Number.isNaN(start) || Number.isNaN(end)) return 0;
  return Math.max(0, end - start);
}

function formatDuration(ms) {
  const value = Number(ms) || 0;
  if (value < 1000) return `${value} ms`;
  if (value < 60_000) return `${(value / 1000).toFixed(1)} s`;
  const minutes = Math.floor(value / 60_000);
  const seconds = Math.round((value % 60_000) / 1000);
  return `${minutes}m ${seconds}s`;
}

function clamp(value, minimum, maximum) {
  return Math.max(minimum, Math.min(maximum, Number(value) || 0));
}
