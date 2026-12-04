/**
 * F1 · 三阶段项目页（讨论 → 计划 → 运行）
 *
 * 铁律（EF 总控方案 §2.2）：
 * 1. 页面不推断阶段状态：讨论/计划/运行三块内容全部来自 `GET /api/v1/workspaces/{session_id}`；
 *    上游不可读是 `availability`，不是错误，也不许在页面上"猜"。
 * 2. 上游地址只来自执行配置，页面只传业务标识（session/plan/binding/mode）。
 * 3. 启动 Run 复用 C 的 `POST /api/v1/execution-runs`；一次表单提交只用一个 Idempotency-Key。
 */

const wsPaths = {
  launcher: ".workspace",
  page: "workspacePage",
};

/** 缓存里的键是元素 id（`workspacePage`），不是路径名；统一从这里取，避免两种写法打架。 */
function wsPageElement() {
  return wsElements[wsPaths.page] || null;
}

const wsState = {
  sessionId: null,
  planRevisionId: null,
  bindingId: null,
  data: null,
  loading: false,
  lastError: null,
  launchKey: null,
  launchSignature: null,
  launching: false,
};

const wsElements = {};

document.addEventListener("DOMContentLoaded", () => {
  wsCacheElements();
  if (!wsPageElement()) return;
  wsBindEvents();
  wsRoute();
});

function wsCacheElements() {
  for (const id of [
    "workspaceSessionInput",
    "workspacePlanInput",
    "workspaceBindingInput",
    "openWorkspaceButton",
    "workspacePage",
    "workspaceTitle",
    "workspaceAvailability",
    "workspaceMeta",
    "workspaceReloadButton",
    "workspaceBackButton",
    "workspaceStages",
    "workspacePlanSection",
    "workspaceRunSection",
    "runStatus",
  ]) {
    wsElements[id] = document.getElementById(id);
  }
  wsElements.runShell = document.querySelector(wsPaths.launcher);
}

function wsBindEvents() {
  wsElements.openWorkspaceButton?.addEventListener("click", () => {
    const sessionId = (wsElements.workspaceSessionInput?.value || "").trim();
    if (!sessionId) {
      showToast("请先填写会话 ID", true);
      wsElements.workspaceSessionInput?.focus();
      return;
    }
    wsOpen(sessionId, {
      planRevisionId: (wsElements.workspacePlanInput?.value || "").trim() || null,
      bindingId: (wsElements.workspaceBindingInput?.value || "").trim() || null,
    });
  });
  wsElements.workspaceReloadButton?.addEventListener("click", () => {
    wsLoad({ force: true }).catch((error) => showToast(error.message, true));
  });
  wsElements.workspaceBackButton?.addEventListener("click", () => {
    window.location.hash = "";
  });
  window.addEventListener("hashchange", wsRoute);

  // 阶段卡片和启动表单分属不同容器，委托挂在整页上，防止启动表单退化成浏览器 GET。
  const page = wsPageElement();
  page?.addEventListener("submit", (event) => {
    const form = event.target.closest("[data-ws-form]");
    if (!form) return;
    event.preventDefault();
    if (form.dataset.wsForm === "launch") wsLaunchRun(form).catch(handleError);
    if (form.dataset.wsForm === "handoff") wsPreviewHandoff(form);
  });
  page?.addEventListener("click", (event) => {
    if (event.target.closest("[data-ws-refresh-after-launch]")) {
      wsLoad({ force: true }).catch(handleError);
    }
  });
}

/* --------------------------------------------------------------- 路由与切换 */

function wsParseRoute() {
  const hash = window.location.hash.replace(/^#/, "");
  const match = /^\/workspace\/([^/?]+)/.exec(hash);
  if (!match) return null;
  const params = new URLSearchParams(hash.split("?")[1] || "");
  return {
    sessionId: decodeURIComponent(match[1]),
    planRevisionId: params.get("plan"),
    bindingId: params.get("binding"),
  };
}

function wsRoute() {
  const route = wsParseRoute();
  if (!route) {
    wsShow(false);
    return;
  }
  const changed =
    route.sessionId !== wsState.sessionId ||
    route.planRevisionId !== wsState.planRevisionId ||
    route.bindingId !== wsState.bindingId;
  wsShow(true);
  if (changed) {
    wsState.sessionId = route.sessionId;
    wsState.planRevisionId = route.planRevisionId;
    wsState.bindingId = route.bindingId;
    wsState.data = null;
    wsState.launchKey = null;
    wsState.launchSignature = null;
    if (wsElements.workspaceSessionInput) wsElements.workspaceSessionInput.value = route.sessionId;
    if (wsElements.workspacePlanInput) wsElements.workspacePlanInput.value = route.planRevisionId || "";
    if (wsElements.workspaceBindingInput) wsElements.workspaceBindingInput.value = route.bindingId || "";
    wsLoad().catch((error) => showToast(error.message, true));
  }
}

function wsOpen(sessionId, { planRevisionId, bindingId } = {}) {
  const params = new URLSearchParams();
  if (planRevisionId) params.set("plan", planRevisionId);
  if (bindingId) params.set("binding", bindingId);
  const query = params.toString();
  window.location.hash = `#/workspace/${encodeURIComponent(sessionId)}${query ? `?${query}` : ""}`;
}

function wsShow(visible) {
  const page = wsPageElement();
  if (!page || !wsElements.runShell) return;
  page.classList.toggle("hidden", !visible);
  wsElements.runShell.classList.toggle("hidden", visible);
  page.classList.toggle("active", visible);
}

/* ------------------------------------------------------------------ 数据加载 */

async function wsLoad({ force = false } = {}) {
  if (!wsState.sessionId || wsState.loading) return;
  if (wsState.data && !force) {
    wsRender();
    return;
  }
  wsState.loading = true;
  wsRenderLoading();
  try {
    const params = new URLSearchParams();
    if (wsState.planRevisionId) params.set("plan_revision_id", wsState.planRevisionId);
    if (wsState.bindingId) params.set("binding_id", wsState.bindingId);
    const query = params.toString();
    wsState.data = await api(
      `/api/v1/workspaces/${encodeURIComponent(wsState.sessionId)}${query ? `?${query}` : ""}`,
    );
    wsState.lastError = null;
  } catch (error) {
    wsState.data = null;
    wsState.lastError = error;
  } finally {
    wsState.loading = false;
    wsRender();
  }
}

/* -------------------------------------------------------------------- 渲染 */

function wsRenderLoading() {
  wsElements.workspaceAvailability.className = "status-badge status-running";
  wsElements.workspaceAvailability.textContent = "读取中";
  wsElements.workspaceStages.innerHTML =
    '<div class="panel-card"><p class="ws-hint">正在只读拉取讨论摘要、计划导出与本地 Run…</p></div>';
  wsElements.workspacePlanSection.innerHTML = "";
  wsElements.workspaceRunSection.innerHTML = "";
}

function wsRender() {
  const data = wsState.data;
  wsElements.workspaceTitle.textContent = data
    ? data.discussion?.summary?.title || wsState.sessionId
    : wsState.sessionId || "项目";
  if (!data) {
    const error = wsState.lastError;
    const code = error instanceof ApiError ? error.code : "UNAVAILABLE";
    wsElements.workspaceAvailability.className = "status-badge status-failed";
    wsElements.workspaceAvailability.textContent = code;
    wsElements.workspaceMeta.textContent = wsErrorHint(code, error);
    wsElements.workspaceStages.innerHTML = wsErrorPanel(error);
    wsElements.workspacePlanSection.innerHTML = "";
    wsElements.workspaceRunSection.innerHTML = "";
    return;
  }
  const overall = wsOverallAvailability(data);
  wsElements.workspaceAvailability.className = `status-badge status-${wsAvailabilityClass(overall)}`;
  wsElements.workspaceAvailability.textContent = overall;
  wsElements.workspaceMeta.textContent = wsMetaLine(data);
  wsElements.workspaceStages.innerHTML = wsStageCards(data);
  wsElements.workspacePlanSection.innerHTML = wsPlanSection(data);
  wsElements.workspaceRunSection.innerHTML = wsLaunchSection(data);
}

function wsMetaLine(data) {
  const parts = [`会话 ${data.correlation_id || wsState.sessionId}`];
  if (data.plan?.plan_revision_id) parts.push(`计划 ${data.plan.plan_revision_id}`);
  if (wsState.bindingId) parts.push(`绑定 ${wsState.bindingId}`);
  parts.push(`本地 Run ${data.runs?.length || 0} 条`);
  return parts.join(" · ");
}

function wsOverallAvailability(data) {
  const values = [data.discussion?.availability, data.plan?.availability];
  if (values.every((value) => value === "AVAILABLE")) return "AVAILABLE";
  if (values.includes("UNAVAILABLE")) return "UNAVAILABLE";
  return "PENDING";
}

function wsAvailabilityClass(value) {
  if (value === "AVAILABLE") return "succeeded";
  if (value === "PENDING") return "waiting_approval";
  return "failed";
}

function wsAvailabilityBadge(value) {
  const text =
    value === "AVAILABLE" ? "可读" : value === "PENDING" ? "待选择" : "上游不可读";
  return `<span class="status-badge status-${wsAvailabilityClass(value)}">${escapeHtml(text)}</span>`;
}

function wsLink(url, label) {
  if (!url) return "";
  return `<a class="ws-link" href="${escapeHtml(url)}" target="_blank" rel="noreferrer noopener">${escapeHtml(label)} ↗</a>`;
}

function wsStageCards(data) {
  return `
    <div class="ws-stage-grid">
      ${wsDiscussionCard(data.discussion || { availability: "UNAVAILABLE" }, data)}
      ${wsPlanCard(data.plan || { availability: "UNAVAILABLE" }, data)}
      ${wsRunsCard(data.runs || [])}
    </div>
  `;
}

function wsDiscussionCard(discussion, data) {
  const available = discussion.availability === "AVAILABLE";
  const summary = discussion.summary || {};
  return `
    <article class="ws-stage-card">
      <header class="ws-stage-head">
        <div>
          <div class="ws-stage-step">阶段 1</div>
          <h2>讨论与签收</h2>
        </div>
        ${wsAvailabilityBadge(discussion.availability)}
      </header>
      ${available ? `
        <dl class="definition-list">
          <dt>会话</dt><dd class="mono">${escapeHtml(discussion.session_id || wsState.sessionId)}</dd>
          <dt>状态</dt><dd>${escapeHtml(discussion.status || "—")}</dd>
          <dt>签收稿</dt><dd class="mono">${escapeHtml(discussion.draft_id || "—")}</dd>
          <dt>签收时间</dt><dd>${escapeHtml(formatTime(discussion.confirmed_at))}</dd>
          <dt>需求条数</dt><dd>${escapeHtml(String(summary.requirement_count ?? "—"))}</dd>
        </dl>
        ${wsLink(discussion.view_url, "打开讨论会话")}
      ` : wsUnavailableHint("讨论服务（discussion_url）")}
      ${wsHandoffForm(discussion, data)}
    </article>
  `;
}

function wsPlanCard(plan, data) {
  const availability = plan.availability || "UNAVAILABLE";
  return `
    <article class="ws-stage-card">
      <header class="ws-stage-head">
        <div>
          <div class="ws-stage-step">阶段 2</div>
          <h2>计划版本</h2>
        </div>
        ${wsAvailabilityBadge(availability)}
      </header>
      ${availability === "PENDING" ? `
        <p class="ws-hint">
          未选择计划版本。在左侧填写计划版本 ID 后刷新（G-02 待主控裁定：当前没有"列出规格下可选计划"的上游接口）。
        </p>
      ` : availability === "UNAVAILABLE" ? wsUnavailableHint("计划服务（planning_url）") : `
        <dl class="definition-list">
          <dt>规格版本</dt><dd class="mono">${escapeHtml(plan.spec_revision_id || "—")}</dd>
          <dt>计划版本</dt><dd class="mono">${escapeHtml(plan.plan_revision_id || "—")}</dd>
          <dt>计划摘要</dt><dd class="mono">${escapeHtml(shortHash(plan.plan_hash))}</dd>
          <dt>校验</dt><dd>${plan.validation_valid ? "通过" : "未通过"}</dd>
          <dt>执行绑定</dt><dd class="mono">${escapeHtml(plan.binding_id || wsState.bindingId || "—")}</dd>
          <dt>任务数</dt><dd>${escapeHtml(String(plan.graph?.tasks?.length ?? 0))}</dd>
        </dl>
        ${wsLink(plan.view_url, "打开计划版本")}
      `}
    </article>
  `;
}

function wsRunsCard(runs) {
  return `
    <article class="ws-stage-card">
      <header class="ws-stage-head">
        <div>
          <div class="ws-stage-step">阶段 3</div>
          <h2>运行记录</h2>
        </div>
        <span class="status-badge status-neutral">${escapeHtml(String(runs.length))} 条</span>
      </header>
      ${runs.length ? `
        <ul class="ws-run-list">
          ${runs
            .map(
              (run) => `
            <li>
              <a class="ws-run-link" href="/?run=${encodeURIComponent(run.run_id)}">
                <span class="mono">${escapeHtml(shortRunId(run.run_id))}</span>
                <span class="status-badge status-${statusClass(run.status)}">${escapeHtml(statusLabel(run.status))}</span>
                ${modeBadge({ source: "execution", mode: run.mode })}
              </a>
            </li>`,
            )
            .join("")}
        </ul>
        <p class="ws-hint">点击任一条跳到实时运行视图（同一页面，SSE 续订自该 Run 的最新序号）。</p>
      ` : '<p class="ws-hint">该会话还没有执行 Run。用下方表单启动一条 Mock Run 试跑。</p>'}
    </article>
  `;
}

function wsUnavailableHint(source) {
  return `<p class="ws-hint ws-hint-warn">
    上游不可读：${escapeHtml(source)} 未响应或未配置。按 03 契约这不是错误，
    availability 保持 UNAVAILABLE；请检查执行配置里的服务地址后点击"刷新"。
  </p>`;
}

/* ------------------------------------------------------- F1-b 签收稿交接表单 */

function wsHandoffForm(discussion, data) {
  const available = discussion.availability === "AVAILABLE";
  return `
    <form class="ws-form" data-ws-form="handoff">
      <div class="ws-form-title">签收稿交接</div>
      <label class="field-label" for="wsHandoffTarget">目标项目</label>
      <input id="wsHandoffTarget" class="field-input" name="target_id"
             value="${escapeHtml(wsState.bindingId || "desktop-todo")}" />
      <label class="field-label" for="wsHandoffRevision">期望签收版本（expected_revision）</label>
      <input id="wsHandoffRevision" class="field-input" name="expected_revision"
             value="${escapeHtml(discussion.draft_id || "")}" />
      <div class="field-hint">
        当前可读签收稿：${escapeHtml(discussion.draft_id || "—")}
        ${discussion.confirmed_at ? ` · 签收于 ${escapeHtml(formatTime(discussion.confirmed_at))}` : ""}
      </div>
      <div class="ws-handoff-result" data-handoff-result></div>
      <div class="ws-form-actions">
        <button class="button button-secondary" type="submit" ${available ? "" : "disabled"}>校验版本</button>
        <button class="button button-primary" type="button" disabled
                title="G-01 待主控裁定">提交交接</button>
      </div>
      <p class="ws-hint ws-hint-warn">
        提交按钮暂不可用：G-01 未获批准。03 契约未定义浏览器可用的转发入口，
        03 §2 又禁止页面直连上游，因此本轮只落地表单与版本冲突呈现，写路由等主控答复后再接。
      </p>
    </form>
  `;
}

function wsPreviewHandoff(form) {
  const slot = form.querySelector("[data-handoff-result]");
  if (!slot) return;
  const expected = (form.querySelector('[name="expected_revision"]')?.value || "").trim();
  const current = wsState.data?.discussion?.draft_id || "";
  if (!expected) {
    slot.innerHTML = '<div class="field-error">期望版本不能为空。</div>';
    return;
  }
  if (expected === current) {
    slot.innerHTML =
      '<div class="ws-note ws-note-ok">版本一致，可以提交（写路由待 G-01 裁定）。</div>';
    return;
  }
  slot.innerHTML = `
    <div class="ws-conflict">
      <div class="ws-conflict-title">版本冲突</div>
      <p>你基于 <span class="mono">${escapeHtml(expected)}</span> 编辑，但上游当前签收稿是
         <span class="mono">${escapeHtml(current || "（未知）")}</span>。</p>
      <p>确认切到当前版本后，交接请求应带 <span class="mono">expected_revision=${escapeHtml(current)}</span> 重新提交。</p>
      <button class="button button-secondary" type="button" disabled
              data-ws-accept-current="${escapeHtml(current)}">以当前版本重新提交（待 G-01）</button>
    </div>
  `;
}

/* ---------------------------------------------------------- F1-c 计划图预览 */

function wsPlanSection(data) {
  const plan = data.plan || {};
  if (plan.availability === "PENDING") {
    return `
      <section class="panel-card">
        <div class="panel-heading"><div>
          <div class="section-label">计划图</div>
          <h2>未选择计划</h2>
        </div></div>
        <p class="ws-hint">在左侧填写计划版本 ID 后刷新，即可按 parallel_batches 分层预览任务图。</p>
      </section>
    `;
  }
  if (plan.availability !== "AVAILABLE" || !plan.graph) {
    return `
      <section class="panel-card">
        <div class="panel-heading"><div>
          <div class="section-label">计划图</div>
          <h2>计划不可读</h2>
        </div></div>
        <p class="ws-hint">上游计划导出未响应，图无法渲染。这不是错误，availability 保持 UNAVAILABLE。</p>
      </section>
    `;
  }
  const tasks = Array.isArray(plan.graph.tasks) ? plan.graph.tasks : [];
  const batches = Array.isArray(plan.graph.parallel_batches) && plan.graph.parallel_batches.length
    ? plan.graph.parallel_batches
    : [tasks.map((task) => task.task_id)];
  const byId = new Map(tasks.map((task) => [task.task_id, task]));
  const columns = batches
    .map(
      (batch, index) => `
      <div class="ws-batch">
        <div class="ws-batch-head">批次 ${index + 1} · 并行 ${batch.length}</div>
        ${batch
          .map((taskId) => {
            const task = byId.get(taskId) || { task_id: taskId, name: taskId, stage: "", dependencies: [] };
            const deps = task.dependencies || [];
            return `
            <div class="ws-plan-task">
              <div class="ws-plan-task-top">
                <span class="mono">${escapeHtml(task.task_id)}</span>
                <span class="ws-plan-stage">${escapeHtml(task.stage || "—")}</span>
              </div>
              <div class="ws-plan-task-name">${escapeHtml(task.name)}</div>
              <div class="ws-plan-task-deps">依赖：${escapeHtml(deps.join(", ") || "无")}</div>
            </div>`;
          })
          .join("")}
      </div>`,
    )
    .join("");
  const edgeCount = Array.isArray(plan.graph.edges) ? plan.graph.edges.length : 0;
  return `
    <section class="panel-card">
      <div class="panel-heading">
        <div>
          <div class="section-label">计划图 · 只读</div>
          <h2>${escapeHtml(plan.plan_revision_id || "计划")}</h2>
        </div>
        <div class="ws-plan-meta">
          批次 ${batches.length} · 任务 ${tasks.length} · 依赖 ${edgeCount}
        </div>
      </div>
      <div class="ws-batch-grid">${columns}</div>
      <p class="ws-hint">
        分层依据服务端给出的 <span class="mono">parallel_batches</span>；同批次任务可并行，
        跨批次必须等上游批次全部完成。计划校验：${plan.validation_valid ? "通过" : "未通过"}。
      </p>
    </section>
  `;
}

/* ------------------------------------------------------- F1-d 启动 Run 表单 */

function wsLaunchSection(data) {
  const plan = data.plan || {};
  const discussion = data.discussion || {};
  const ready = plan.availability === "AVAILABLE";
  const planId = plan.plan_revision_id || wsState.planRevisionId || "";
  const bindingId = plan.binding_id || wsState.bindingId || "";
  return `
    <section class="panel-card">
      <div class="panel-heading">
        <div>
          <div class="section-label">启动执行 Run</div>
          <h2>用当前计划版本启动</h2>
        </div>
        ${ready ? "" : '<span class="status-badge status-waiting_approval">计划未就绪</span>'}
      </div>
      <form class="ws-form ws-form-inline" data-ws-form="launch">
        <label class="field-label" for="wsLaunchMode">执行模式</label>
        <select id="wsLaunchMode" class="field-input" name="mode">
          <option value="MOCK">MOCK · 不启动真实代理</option>
          <option value="REAL">REAL · 启动本机编码代理（写入隔离工作区）</option>
        </select>
        <label class="field-label" for="wsLaunchPlan">计划版本 ID</label>
        <input id="wsLaunchPlan" class="field-input" name="plan_revision_id"
               value="${escapeHtml(planId)}" placeholder="plan-desktop-todo-full-1" />
        <label class="field-label" for="wsLaunchBinding">执行绑定 ID</label>
        <input id="wsLaunchBinding" class="field-input" name="binding_id"
               value="${escapeHtml(bindingId)}" placeholder="binding-desktop-todo-full-1" />
        <div class="field-hint">
          会话 ${escapeHtml(data.correlation_id || wsState.sessionId)}
          · 签收稿 ${escapeHtml(discussion.draft_id || "—")}
          · 同一 UUID 仅用于一次表单提交，重复点击不会创建第二个 Run。
        </div>
        <div class="field-error hidden" data-ws-launch-error></div>
        <div class="ws-form-actions">
          <button class="button button-primary" type="submit" ${ready ? "" : "disabled"}>
            启动 Run
          </button>
        </div>
      </form>
      <p class="ws-hint ws-hint-warn">
        REAL 模式由 C 的执行服务检查执行器与工作区沙箱；执行器未登记返回
        <span class="mono">EXECUTOR_UNAVAILABLE</span>，沙箱不可用返回
        <span class="mono">CHECK_SANDBOX_UNAVAILABLE</span>，页面如实显示。
      </p>
    </section>
  `;
}

async function wsLaunchRun(form) {
  if (wsState.launching) return;
  const mode = form.querySelector('[name="mode"]')?.value || "MOCK";
  const planRevisionId = (form.querySelector('[name="plan_revision_id"]')?.value || "").trim();
  const bindingId = (form.querySelector('[name="binding_id"]')?.value || "").trim();
  const draftId = wsState.data?.discussion?.draft_id;
  const errorSlot = form.querySelector("[data-ws-launch-error]");
  const button = form.querySelector('button[type="submit"]');

  if (!planRevisionId || !bindingId) {
    wsLaunchError(errorSlot, "计划版本 ID 与执行绑定 ID 都是必填项。");
    return;
  }
  if (!draftId) {
    wsLaunchError(errorSlot, "讨论服务未提供签收稿 ID，无法启动执行 Run（需 SOURCE_MISMATCH 前的签收凭证）。");
    return;
  }
  // 同一次表单提交复用一个 Key：内容不变时重试不产生第二个 Run；改了字段就换 Key。
  const signature = JSON.stringify({
    session_id: wsState.sessionId,
    draft_id: draftId,
    plan_revision_id: planRevisionId,
    binding_id: bindingId,
    mode,
  });
  if (wsState.launchSignature !== signature) {
    wsState.launchSignature = signature;
    wsState.launchKey = newIdempotencyKey();
  }
  wsState.launching = true;
  if (button) button.disabled = true;
  wsLaunchError(errorSlot, null);
  try {
    const snapshot = await api("/api/v1/execution-runs", {
      method: "POST",
      headers: { "Idempotency-Key": wsState.launchKey },
      body: JSON.stringify({
        session_id: wsState.sessionId,
        draft_id: draftId,
        plan_revision_id: planRevisionId,
        binding_id: bindingId,
        mode,
      }),
    });
    const runId = snapshot?.run?.id;
    showToast(`已创建 ${shortRunId(runId)}（${mode}）`);
    if (runId) {
      window.location.href = `/?run=${encodeURIComponent(runId)}`;
      return;
    }
    wsLoad({ force: true }).catch(handleError);
  } catch (error) {
    const info = error instanceof ApiError ? commandErrorInfo(error) : { message: String(error.message) };
    wsLaunchError(errorSlot, info.message);
    showToast(info.message, true);
  } finally {
    wsState.launching = false;
    if (button) button.disabled = false;
  }
}

function wsLaunchError(slot, message) {
  if (!slot) return;
  slot.textContent = message || "";
  slot.classList.toggle("hidden", !message);
}

function wsErrorHint(code, error) {
  const hints = {
    EXECUTION_NOT_CONFIGURED: "执行服务未配置：用 --execution-config 指向本机配置后重启。",
    EXECUTION_ALREADY_RUNNING: "数据目录被另一个执行服务占用，请更换 --data-dir。",
    ORIGIN_FORBIDDEN: "请用 127.0.0.1 访问本页，非同源请求会被拒绝。",
    INVALID_REQUEST: "请求参数不合法：会话/计划/绑定 ID 只能是 [A-Za-z0-9_-]。",
    INTERNAL_ERROR: "服务端内部错误，请查看服务端日志。",
  };
  return hints[code] || (error?.message ?? "无法读取工作台数据。");
}

function wsErrorPanel(error) {
  const code = error instanceof ApiError ? error.code : "UNAVAILABLE";
  return `
    <div class="panel-card">
      <div class="section-label">工作台不可读</div>
      <h2>${escapeHtml(code)}</h2>
      <p class="ws-hint">${escapeHtml(wsErrorHint(code, error))}</p>
      <p class="ws-hint">上游不可读（discussion_url / planning_url 无响应）也只会让三阶段卡片显示 UNAVAILABLE，
        不会让整页 500；这里出现错误码说明请求本身被拒绝。</p>
    </div>
  `;
}
