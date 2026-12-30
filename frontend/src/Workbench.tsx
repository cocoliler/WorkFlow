import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { ApiError, api, deleteDiscussion, discussionPath, readMessages } from './discussions';
import type { Action, ChangeScope, ClarificationAnswer, Decision, DirectedType, Finding, Handoff, Message, Session, Task,
  LocalDiscussionPage, UserInteraction, UserInteractionType } from './discussions';
import type { SpecReference } from './DiscussionSpec';
import { DiscussionSpecInspector } from './InspectorPanel';
import { WorkspaceContent } from './WorkspaceContent';

import { useProject } from './ProjectContext';
import { paneCss, usePaneSize } from './PaneResize';
import { useWorkspaceMemory, useWorkspaceState } from './workspaceMemory';
import { ClarificationForm } from './ClarificationForm';
import { AgentMessageText, DiscussionMessageText, IssueLinkContext, MessageOriginal, MessageReferenceContext } from './DiscussionMessageText';
import { IssueReferenceDialog } from './IssueReferenceDialog';
import { ChallengeIssues, useChallengeIssues } from './ChallengeIssues';
import { ClarificationRecord } from './ClarificationRecord';
import { legacyClarificationAnswers, legacyClarificationQuestions } from './clarificationReading';
import { ProjectSidebar } from './ProjectSidebar';
import { DiscussionAvatar } from './DiscussionAvatar';
import { SidebarIcon } from './SidebarIcon';
import { agentTeam, sessionTitle, teamStatuses } from './sidebarModel';
import { ReviewConclusion, ReviewFindings } from './ReviewFindings';
import { ArtifactCard, ProgressEvents, SpeechCard } from './DiscussionCards';
import { WorkingDraftCard } from './WorkingDraftCard';
import type { EngineeringStatus } from './EngineeringHandoff';
import { reviewGate, revisionProposal } from './designReview';
import { SpecGapCard } from './SpecGapCard';
import { ChangeImpactCard, type ImpactProposal, type ImpactReport } from './ChangeImpactCard';
import { canPreparePreview, groupChanges } from './changeFlow';
import { ExecutionFeedback } from './ExecutionFeedback';
import { SpecPatchCard } from './SpecPatchCard';
import { DiscussionActivity } from './DiscussionActivity';
import { DirectedMessageActions, DirectedTaskState } from './DirectedInteraction';
import { ComposerIcon, ComposerMenu, type Command } from './ComposerMenu';
import { ComposerEditor, ComposerToolbar } from './ComposerParts';
import { AgentComposer } from './AgentComposer';
import { comparisonOptions, emptyContext, selectContext, directedLabels, resolveComposerMode, selectableRoles } from './directedInteractions';
import { RequirementConsolidation } from './RequirementConsolidation';
import { discussionArtifact, discussionBudgetError, displayModes, groupDiscussionMessages, isCriticalMessage, timelineEntries, visibleMessages, workingDraftStatus } from './discussionTimeline';
import type { DisplayMode } from './discussionTimeline';
import './workbench.css';
import './sidebar.css';
import './discussionLayout.css';
import './composer.css';
import './visualHierarchy.css';
import { discardSubmittedNotes, revisionReason, type RevisionNote } from './specRevisionNotes';

const statusLabels: Record<string, string> = {
  clarifying: '澄清需求', discussing: '讨论中', reviewing: '评审中', awaiting_confirmation: '待人工审阅',
  completed: '已签收', paused: '已暂停', canceled: '已取消',
};
const waitingLabels: Record<string, string> = {
  host_agenda: '等待主持人提交议题', host_decision: '等待主持人调度', role_results: '等待角色结果',
  user_input: '等待你补充信息', review: '等待独立评审', none: '当前没有待处理的调度',
};
const agentPhaseLabels: Record<string, string> = {
  statements: '专业角色正在并行发言', challenge: '质疑者正在审视本轮发言', responses: '专业角色正在回应问题',
  stances: '专业角色正在独立比较方案', integration: '主持人正在整合讨论', drafting: '主持人正在撰写规格',
};
const roleLabels: Record<string, string> = {
  user: '你', host: '主持人', product: '产品经理', research: '用户研究员', architect: '技术架构师',
  designer: '用户体验设计师', business: '商业分析', challenger: '质疑者', recorder: '记录员', reviewer: '独立评审',
};
const roleDuties: Record<string, string> = {
  host: '组织议题、分派任务并整合协作结论。',
  challenger: '检查方案的关键风险、遗漏和验证条件。',
  reviewer: '独立核查冻结候选稿、验收条件与证据。',
  recorder: '整理协作记录与成果。',
  product: '梳理产品范围、需求优先级和验收条件。',
  architect: '核对架构、接口、数据和系统边界。',
  designer: '审查交互流程、体验与可访问性。',
  research: '核对用户证据、假设和待验证事项。',
  business: '分析市场、竞品和商业假设。',
};
const roleFailureLabels: Record<string, string> = {
  output_truncated: '模型输出超过长度上限',
  timeout: '模型响应超时', rate_limit: '模型服务调用受限',
  invalid_output: '结果未通过校验', PROCESS_INTERRUPTED: '执行服务中断',
};
const participantLabels: Record<string, string> = {
  queued: '待执行', running: '进行中', done: '已发言', succeeded: '已完成', failed: '失败',
  pending: '待执行', ignored: '已忽略', abandoned: '已放弃', timed_out: '已超时', cancelled: '已取消',
};
const kindLabels: Record<string, string> = {
  user_input: '用户输入', agenda: '议题', clarification: '澄清', statement: '角色建议', challenge: '质疑',
  response: '回应', stance: '方案立场', integration: '整合', draft: '草稿', review: '评审', decision: '决定', system: '系统',
};
const taskLabels = { ...kindLabels, ...directedLabels, statement: '专业角色发言', integration: '整合讨论结果',
  scoring: '方案比较与评分', draft: '撰写规格草稿' } as Record<string, string>;
const storageKey = 'design-room.discussion';
const specVisibilityKey = 'design-room.spec-visibility';
const displayModeKey = 'design-room.discussion-display';
const defaultActions = [
  ['submit_agenda', '提交主持人议题'], ['propose', '提交主持人调度'],
  ['submit_output', '提交角色结果'], ['submit_review', '提交评审结论'], ['abandon_task', '放弃角色任务'],
] as const;

function readStorage(key: string) {
  try { return localStorage.getItem(key); } catch { return null; }
}

function saveStorage(key: string, value: string | null) {
  try { if (value) localStorage.setItem(key, value); else localStorage.removeItem(key); }
  catch { /* The current session remains usable when storage is disabled. */ }
}

function describeError(error: unknown) {
  return error instanceof Error ? error.message : '无法连接讨论服务。';
}

function describeAgentDiagnostic(role: string, diagnostic: string) {
  if (/^HTTP \d{3}$/.test(diagnostic)) return `模型服务返回 ${diagnostic}。`;
  if (/^literal_error at objections\/\d+\/severity$/.test(diagnostic)) {
    return '异议的严重级别超出了允许范围。重试会核对严重级别，并保留异议的依据和关闭条件。';
  }
  if (diagnostic.includes('reference.unknown_id at /content/business_flows/')) {
    const step = diagnostic.match(/\/steps\/(\d+)\/(module_id|actor_id)/);
    if (step) {
      const reference = step[2] === 'module_id' ? '模块' : '角色';
      return `业务流程第 ${Number(step[1]) + 1} 步引用了当前草稿中不存在的${reference}。继续生成会使用当前有效标识修正该步骤。`;
    }
  }
  if (diagnostic.startsWith('invalid_json at ')) {
    return '模型返回的内容无法解析。重试会要求模型重新生成完整结果。';
  }
  if (role === 'host' && (diagnostic === 'extra_forbidden at content' || diagnostic.startsWith('extra_forbidden at content/'))) {
    return '主持人的草稿包含当前格式不支持的字段。重试会要求按草稿格式重新生成。';
  }
  const page = diagnostic.match(/^requirements:(.+?):(\d+):(\d+): (.+)$/);
  if (page) {
    const scope = page[1] === 'global' ? '全局需求' : `模块「${page[1]}」的需求`;
    const reason = page[4] === '需求段数量、来源映射或分页状态无效'
      ? '模型返回的条数、来源或分页标记不符合要求。'
      : page[4];
    return `${scope}未通过校验。${reason}`;
  }
  if (/globally unique|ambiguous working draft target/i.test(diagnostic)) {
    return '初稿的不同章节复用了同一个条目标识。继续生成会保留已完成章节，并只修正冲突章节的唯一标识。';
  }
  if (diagnostic.startsWith('plan:')) {
    if (diagnostic.startsWith('plan: action:')) return '模型选择的初稿操作与当前阶段不符。继续生成时会重新核对新建或更新操作。';
    return '模型返回的初稿计划格式不正确。继续生成时会重新校验计划，保留已完成的内容。';
  }
  if (diagnostic.includes('initial_outline')) return '主持人未能生成可用的初始设计框架。重试会根据当前需求重新开题。';
  if (diagnostic.startsWith('delivery preflight:')) return `稿件未通过导入预检，重试会修正规格。${diagnostic.replace('delivery preflight: ', '')}`;
  if (diagnostic.includes('scorecard')) return '方案评分未通过校验，重试会检查方案编号和五个评分维度。';
  if (/new_findings|reassessments|closed findings|account for all previous issues/.test(diagnostic)) {
    return '评审记录未通过校验，重试会分开登记新问题和复核历史问题。';
  }
  if (diagnostic.startsWith('role output fields must match')) return '角色返回的内容与当前任务不匹配，重试会按本轮任务重新生成。';
  if (diagnostic.includes('stances')) return '方案立场未通过校验，重试会逐项核对候选方案。';
  if (diagnostic.includes('responses')) return '问题回应未通过校验，重试会逐条核对已指派的问题。';
  if (/^missing at (?:source_seqs|findings\/\d+\/source_seqs)$/.test(diagnostic)) {
    return `${roleLabels[role] ?? role}的输出缺少消息引用，重试会重新核对引用。`;
  }
  if (diagnostic.startsWith('requirement_changes')) return '主持人的需求变更记录未通过校验，重试会重新核对旧需求的去向。';
  return `输出校验失败：${diagnostic}`;
}

function ChangeGroups({ groups, render }: {
  groups: ReturnType<typeof groupChanges>;
  render: (item: ReturnType<typeof groupChanges>['active'][number]) => React.ReactNode;
}) {
  const [open, setOpen] = useState(false);
  return <>
    {groups.active.map(render)}
    {!!groups.history.length && <details className="change-impact" onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>变更历史（{groups.history.length}）</summary>
      {open && groups.history.map(render)}
    </details>}
  </>;
}

function isAtThreadBottom(list: HTMLDivElement) {
  // scrollTop can be fractional, while scrollHeight and clientHeight are rounded.
  return list.scrollHeight - list.scrollTop - list.clientHeight < 2;
}

function usesAgentPreview(message: Message) {
  return message.role !== 'user' && message.kind !== 'system' && message.kind !== 'clarification';
}

function discussionRoundStarts(messages: Message[]) {
  const starts = new Map<number, Message>();
  for (const message of messages) {
    if (message.round_no !== undefined && !starts.has(message.round_no)) starts.set(message.round_no, message);
  }
  return [...starts.entries()];
}

type PlanningReference = { sid: string; draftId: string; requirementId?: string };

export function DiscussionWorkspace({ openDemo, openPlanning, reference, clearReference }: {
  openDemo: () => void;
  openPlanning: (draftId: string) => void;
  reference: PlanningReference | null;
  clearReference: () => void;

}) {
  const { projectId, project } = useProject();
  const sessionKey = storageKey + '.' + projectId;
  const ideaKey = 'workflow.idea.' + projectId;
  const readDraft = (key: string) => {
    try { return sessionStorage.getItem(key) ?? ''; } catch { return ''; }
  };
  const [pendingPlanningReference, setPendingPlanningReference] = useState<{
    sid: string; draftId: string; requirementId?: string;
  } | null>(null);
  const [creating, setCreating] = useState(false);
  const creatingDiscussion = useRef(false);
  const memory = useWorkspaceMemory();
  const contextSize = usePaneSize('workflow.width.discussion', 264, 205, 382, 'right');
  const inspectorSize = usePaneSize('workflow.width.spec', 398, 290, 520, 'left');
  const pendingScroll = useRef<number | undefined>(undefined);
  const [id, setId] = useState(() => {
    const saved = readStorage(sessionKey) || (readStorage("design-room.project") === projectId ? readStorage(storageKey) : null);
    // Reopen the project on its latest discussion unless a draft or explicit link needs attention.
    if (project.stage === 'discussion' || reference || readDraft(ideaKey) ||
        (saved && readDraft('workflow.composer.' + projectId + '.' + saved))) return saved;
    return null;
  });
  const [session, setSession] = useState<Session | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [taskSelection, setTaskSelection] = useState<{ role: string; task?: Task } | null>(null);
  const [selectedIssue, setSelectedIssue] = useState<string | null>(null);
  const taskDialog = useRef<HTMLDialogElement>(null);
  const [roleUsage, setRoleUsage] = useState<{ role: string; sessionId: string; tokens: number; observed: number; calls: number } | null>(null);
  const [handoff, setHandoff] = useState<Handoff | null>(null);
  const [idea, setIdea] = useState(() => readDraft(ideaKey));
  const [restoring, setRestoring] = useState(() => !id && !idea && !reference);
  const unavailableId = useRef<string | null>(null);
  const [text, setText] = useState(() => id ? readDraft('workflow.composer.' + projectId + '.' + id) : '');
  const [reply, setReply] = useWorkspaceState<number | null>('discussion.reply', () => null);
  const [analysisRole, setAnalysisRole] = useWorkspaceState('discussion.analysisRole', () => '');
  const [optionText, setOptionText] = useWorkspaceState('discussion.options', () => '');
  const [directedContext, setDirectedContext] = useWorkspaceState('discussion.context', () => emptyContext);
  const [interactionMode, setInteractionMode] = useWorkspaceState<UserInteractionType>('discussion.mode', () => 'question');
  const [changeScope, setChangeScope] = useWorkspaceState<ChangeScope>('discussion.scope', () => 'global');
  const dirtyReview = useRef<{session: string; draft: string} | null>(null);
  const [checkingGaps, setCheckingGaps] = useState(false);
  const [gapStatus, setGapStatus] = useState('');
  const [engineeringCheck, setEngineeringCheck] = useState(0);
  const [impactRefresh, setImpactRefresh] = useState(0);
  const [impactData, setImpactData] = useState<{ id: string; version: number; block?: string | null;
    proposals: ImpactProposal[]; reports: ImpactReport[] }>();
  const publicationBlock = impactData && impactData.id === session?.id && impactData.version === session.state_version
    ? impactData.block : '正在核对当前版本的变更权限…';
  const changes = useMemo(() => impactData && impactData.id === session?.id
    ? groupChanges(impactData.proposals, impactData.reports) : undefined, [impactData, session?.id]);
  const [analyzingChange, setAnalyzingChange] = useState<string>();
  const [previewingChange, setPreviewingChange] = useState<string>();
  const canceledAnalyses = useRef(new Set<string>());
  const [showProgress, setShowProgress] = useState(false);
  const [highlight, setHighlight] = useState<number | null>(null);
  const [mode, setMode] = useState<DisplayMode>(() => {
    const saved = readStorage(displayModeKey);
    return saved === 'compact' || saved === 'detailed' ? saved : 'standard';
  });
  const [activityRevision, setActivityRevision] = useState(0);
  const [workingRef, setWorkingRef] = useState<{ id: string | null } | null>(null);
  const [itemRef, setItemRef] = useWorkspaceState<SpecReference | null>('discussion.specReference', () => null);
  const [showWorking, setShowWorking] = useWorkspaceState('discussion.showWorking', () => false);
  const [specCollapsed, setSpecCollapsed] = useState(() => readStorage(specVisibilityKey) !== 'open');
  const revealSpec = useRef<HTMLButtonElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [readError, setReadError] = useState('');
  const [findings, setFindings] = useState<Finding[]>([]);
  const [answerToEdit, setAnswerToEdit] = useState<number | null>(null);
  const [revision, setRevision] = useWorkspaceState<{ draftId: string; version: number; inputVersion: number; reviewSeq?: number; text: string; reopen?: boolean; notes?: RevisionNote[] } | null>('discussion.revision', () => null);
  const savedRevisions = useRef(new Map<string, NonNullable<typeof revision>>());
  const [action, setAction] = useState<Action | ''>('');
  const [payload, setPayload] = useState('');
  const [agendaDraft, setAgendaDraft] = useState<{ version: number; text: string } | null>(null);
  const thread = useRef<HTMLDivElement>(null);
  const readingAnchor = useRef<{ element?: HTMLElement; offset: number; scrollTop: number; follow: boolean } | null>(null);
  const composer = useRef<HTMLTextAreaElement>(null);
  const [canJumpToBottom, setCanJumpToBottom] = useState(false);
  const [activeRound, setActiveRound] = useState<number | null>(null);
  const primaryMessages = useMemo(() => new Set(visibleMessages(messages, 'compact', null).map(message => message.seq)), [messages]);
  const rounds = useMemo(() => groupDiscussionMessages(messages).map(group => ({ ...group, entries: timelineEntries(group.messages) })), [messages]);
  const [expandedRounds, setExpandedRounds] = useState<Set<number>>(() => new Set());
  const messageAuthors = useMemo(() => new Map(messages.map(message =>
    [message.seq, roleLabels[message.role] ?? message.role])), [messages]);
  const messagesBySeq = useMemo(() => new Map(messages.map(message => [message.seq, message])), [messages]);
  const readChallengeIssue = useChallengeIssues(session?.id, session?.state_version);
  const taskResults = useMemo(() => new Map(messages.flatMap((message) => message.task_id ? [[message.task_id, message.seq] as const] : [])), [messages]);
  const roundStarts = useMemo(() => discussionRoundStarts(messages), [messages]);
  const reviews = session?.reviews;
  const reviewsByMessage = useMemo(() => {
    const entries = new Map<number, Session['reviews'][number]>();
    let index = 0;
    // The engine appends one independent review message for each review record, in the same order.
    for (const message of messages) {
      if (message.role !== 'reviewer' || message.kind !== 'review') continue;
      const review = reviews?.[index++];
      if (review) entries.set(message.seq, review);
    }
    return entries;
  }, [messages, reviews]);
  const projectIdeaField = useRef<HTMLTextAreaElement>(null);
  const sessionRead = useRef<AbortController | null>(null);
  const shouldScroll = useRef(true);
  const refresh = useRef<() => Promise<void>>(async () => {});
  const pending = useRef(new Map<string, { key: string; body: object }>());
  const writing = useRef<symbol | null>(null);
  const contextTrigger = useRef<HTMLButtonElement>(null);
  const unsent = useRef(new Map<string, {
    text: string; reply: number | null; role: string; options: string; context: typeof emptyContext;
    mode: UserInteractionType; scope: ChangeScope;
  }>());

  useEffect(() => {
    try { if (idea) sessionStorage.setItem(ideaKey, idea); else sessionStorage.removeItem(ideaKey); } catch { /* This tab keeps the draft. */ }
  }, [idea, ideaKey]);
  useEffect(() => {
    if (!id) return;
    const key = 'workflow.composer.' + projectId + '.' + id;
    try { if (text) sessionStorage.setItem(key, text); else sessionStorage.removeItem(key); } catch { /* This tab keeps the draft. */ }
  }, [id, text, projectId]);

  useEffect(() => {
    if (!restoring || id) return;
    const controller = new AbortController();
    const params = new URLSearchParams({ project_id: projectId, limit: '2' });
    refresh.current = () => api<LocalDiscussionPage>(`/discussions?${params}`, undefined, undefined, controller.signal)
      .then(page => {
        if (controller.signal.aborted) return;
        const latest = page.items.find(item => item.project_id === projectId && item.id !== unavailableId.current);
        if (latest) selectSession(latest.id);
        else { setReadError(''); setRestoring(false); }
      }).catch(cause => {
        if (!controller.signal.aborted) setReadError(describeError(cause));
      });
    void refresh.current();
    return () => controller.abort();
  }, [restoring, id, projectId]);

  const updateThreadPosition = useCallback((list: HTMLDivElement) => {
    const atBottom = isAtThreadBottom(list);
    setCanJumpToBottom(!atBottom);
    if (atBottom) {
      setActiveRound(roundStarts.at(-1)?.[0] ?? null);
      return;
    }
    const top = list.getBoundingClientRect().top + 28;
    let visible = roundStarts[0]?.[0] ?? null;
    for (const [round, message] of roundStarts) {
      const target = document.getElementById(`message-${message.seq}`)?.closest('.discussion-round');
      if (target && target.getBoundingClientRect().top > top) break;
      if (target) visible = round;
    }
    setActiveRound(visible);
  }, [roundStarts]);

  useEffect(() => {
    if (!id || session?.id !== id) return;
    const controller = new AbortController();
    const path = discussionPath(id);
    void Promise.all([
      api<{ items: ImpactProposal[] }>(path + '/changes', undefined, undefined, controller.signal),
      api<{ items: ImpactReport[]; state_version: number; publication_block: string | null }>(
        path + '/impact-reports', undefined, undefined, controller.signal),
    ]).then(([proposals, reports]) => {
      if (!controller.signal.aborted) setImpactData({ id, version: reports.state_version, block: reports.publication_block,
        proposals: proposals.items, reports: reports.items });
    }).catch(cause => {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '读取影响报告失败');
    });
    return () => controller.abort();
  }, [id, session?.id, session?.state_version, impactRefresh]);

  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    sessionRead.current = controller;
    let cursor = 0;
    let inflight: Promise<void> | null = null;
    let resync = false;
    let stream: EventSource | null = null;
    function sync() {
      if (controller.signal.aborted) return Promise.resolve();
      if (inflight) { resync = true; return inflight; }
      inflight = (async () => {
        let snapshotReceived = false;
        try {
          const next = await api<Session>(discussionPath(id!), undefined, undefined, controller.signal);
          if (controller.signal.aborted) return;
          if (next.project_id !== projectId) throw new ApiError('当前项目中没有此会话', 404, 'NOT_FOUND');
          snapshotReceived = true;
          if (!stream && typeof EventSource !== 'undefined') {
            stream = new EventSource(`/api/v1${discussionPath(id!)}/events`);
            stream.addEventListener('change', syncActivity);
          }
          setSession((current) => current?.id === next.id && (current.state_version > next.state_version || (
            current.state_version === next.state_version && current.export_url === next.export_url &&
            JSON.stringify(current.signoff_readiness) === JSON.stringify(next.signoff_readiness) &&
            JSON.stringify(current.participants) === JSON.stringify(next.participants) &&
            JSON.stringify(current.adaptive_draft) === JSON.stringify(next.adaptive_draft) &&
            JSON.stringify(current.design_progress) === JSON.stringify(next.design_progress)
          )) ? current : next);
          saveStorage(sessionKey, next.id);
          // The working draft is present in the snapshot and can render while history is loading.
          const batch = next.last_seq > cursor ? await readMessages(id!, cursor, controller.signal) : [];
          if (controller.signal.aborted) return;
          if (batch.length) {
            cursor = batch[batch.length - 1].seq;
            setMessages((current) => [...current, ...batch]);
          }
          setReadError('');
        } catch (cause) {
          if (controller.signal.aborted) return;
          if (!snapshotReceived && cause instanceof ApiError && cause.status === 404) {
            if (readStorage("design-room.project") === projectId && readStorage(storageKey) === id) saveStorage(storageKey, null);
            unavailableId.current = id;
            selectSession(null);
            setPendingPlanningReference(null);
            setRestoring(true);
            return;
          }
          setReadError(describeError(cause));
        }
      })().finally(() => {
        inflight = null;
        if (resync) { resync = false; void sync(); }
      });
      return inflight;
    }
    refresh.current = sync;
    void sync();

    function syncActivity() {
      setActivityRevision((value) => value + 1);
      void sync();
    }

    let fallbackTicks = 0;
    const timer = window.setInterval(() => {
      if (!stream || stream.readyState !== EventSource.OPEN || ++fallbackTicks >= 6) {
        fallbackTicks = 0;
        syncActivity();
      }
    }, 2500);
    return () => { controller.abort(); stream?.close(); window.clearInterval(timer); };
  }, [id, projectId, sessionKey]);

  const scrollKey = projectId + ':discussion.scroll.' + id;
  useLayoutEffect(() => {
    const value = memory.get(scrollKey);
    pendingScroll.current = typeof value === 'number' ? value : undefined;
    const list = thread.current;
    return () => { if (id && list && pendingScroll.current === undefined) memory.set(scrollKey, list.scrollTop); };
  }, [id, memory, scrollKey]);
  useLayoutEffect(() => {
    const list = thread.current;
    if (!list) return;
    if (pendingScroll.current !== undefined) {
      if (session?.id !== id || (!messages.length && session.last_seq > 0)) return;
      list.scrollTop = pendingScroll.current;
      pendingScroll.current = undefined;
      shouldScroll.current = false;
      updateThreadPosition(list);
      return;
    }
    if (session?.status === 'completed' && messages.length && shouldScroll.current && !readingAnchor.current && !highlight) {
      list.scrollTop = 0;
      shouldScroll.current = false;
    }
    if (shouldScroll.current && !readingAnchor.current) {
      const target = list.querySelector(':scope > .clarification-card:not([hidden])');
      list.scrollTop = target
        ? list.scrollTop + target.getBoundingClientRect().top - list.getBoundingClientRect().top - 12
        : list.scrollHeight;
    }
    updateThreadPosition(list);
  }, [messages.length, id, session?.id, session?.initial_draft?.draft_id, session?.active_draft?.draft_id, updateThreadPosition]);

  useEffect(() => {
    const list = thread.current;
    if (!list) return;
    const observer = new ResizeObserver(() => updateThreadPosition(list));
    observer.observe(list);
    return () => observer.disconnect();
  }, [updateThreadPosition]);

  useEffect(() => {
    if (taskSelection && !taskDialog.current?.open) taskDialog.current?.showModal();
  }, [taskSelection]);

  useEffect(() => {
    const role = taskSelection?.role;
    if (!id || !role) return;
    const controller = new AbortController();
    type Usage = { real_calls: number; known_token_subtotals: { total_tokens: number | null }; token_observed_calls: { total_tokens: number } };
    void api<{ cost_usage?: { by_role: Record<string, Usage> } }>(
      `${discussionPath(id)}/draft-metrics`, undefined, undefined, controller.signal,
    ).then(data => {
      const usage = data.cost_usage?.by_role[role];
      const tokens = usage?.known_token_subtotals.total_tokens;
      if (!controller.signal.aborted && usage && tokens != null) {
        setRoleUsage({ role, sessionId: id, tokens, observed: usage.token_observed_calls.total_tokens, calls: usage.real_calls });
      }
    }).catch(() => { /* Optional measurement. The role details remain available. */ });
    return () => { controller.abort(); setRoleUsage(null); };
  }, [id, taskSelection?.role, activityRevision]);

  function selectSession(nextId: string | null) {
    setRestoring(false);
    sessionRead.current?.abort();
    if (id) unsent.current.set(id, { text, reply, role: analysisRole, options: optionText, context: directedContext,
      mode: interactionMode, scope: changeScope });
    const restored = nextId ? unsent.current.get(nextId) : undefined;
    writing.current = null;
    setBusy(false);
    saveStorage(sessionKey, nextId);
    setExpandedRounds(new Set());
    setId(nextId);
    setSession(null);
    setMessages([]);
    setTasks([]);
    setTaskSelection(null);
    setSelectedIssue(null);
    setHandoff(null);
    setError('');
    setReadError('');
    setFindings([]);
    setAnswerToEdit(null);
    setRevision(null);
    setText(restored?.text ?? (nextId ? readDraft('workflow.composer.' + projectId + '.' + nextId) : ''));
    setReply(restored?.reply ?? null);
    setAnalysisRole(restored?.role ?? '');
    setOptionText(restored?.options ?? '');
    setDirectedContext(restored?.context ?? emptyContext);
    setInteractionMode(restored?.mode ?? 'question');
    setChangeScope(restored?.scope ?? 'global');
    setShowProgress(false);
    setAction('');
    setPayload('');
    setAgendaDraft(null);
    setHighlight(null);
    setItemRef(null);
    setWorkingRef(null);
    setShowWorking(false);
    readingAnchor.current = null;
    shouldScroll.current = true;
    setCanJumpToBottom(false);
    setActiveRound(null);
    if (!nextId) requestAnimationFrame(() => projectIdeaField.current?.focus());
  }

  const preserveReading = useCallback((action: () => void) => {
    const list = thread.current;
    if (list?.getClientRects().length) {
      const top = list.getBoundingClientRect().top;
      const element = [...list.querySelectorAll<HTMLElement>('.message[id], .discussion-round > summary')]
        .find(node => node.getClientRects().length && node.getBoundingClientRect().bottom > top);
      readingAnchor.current = { element, offset: (element?.getBoundingClientRect().top ?? top) - top,
        scrollTop: list.scrollTop, follow: isAtThreadBottom(list) };
      shouldScroll.current = false;
    }
    action();
    requestAnimationFrame(() => {
      const anchor = readingAnchor.current;
      if (!anchor || !list?.getClientRects().length) return;
      const offset = anchor.element?.getClientRects().length
        ? anchor.element.getBoundingClientRect().top - list.getBoundingClientRect().top - anchor.offset : null;
      list.scrollTop = anchor.follow ? list.scrollHeight : offset === null ? anchor.scrollTop : list.scrollTop + offset;
      shouldScroll.current = anchor.follow;
      readingAnchor.current = null;
      updateThreadPosition(list);
    });
  }, [updateThreadPosition]);

  function setSpecVisibility(collapsed: boolean) {
    preserveReading(() => setSpecCollapsed(collapsed));
    saveStorage(specVisibilityKey, collapsed ? 'collapsed' : 'open');
  }

  function collapseSpec() {
    setSpecVisibility(true);
    requestAnimationFrame(() => revealSpec.current?.focus({ preventScroll: true }));
  }

  function showSpec() {
    setSpecVisibility(false);
    requestAnimationFrame(() => document.getElementById('live-spec-title')?.focus({ preventScroll: true }));
  }

  useEffect(() => {
    if (!reference) return;
    if (reference.sid !== id) {
      selectSession(reference.sid);
      setPendingPlanningReference(reference);
    } else showReference(reference.requirementId ?? null, reference.draftId);
    clearReference();
  }, [reference]);

  useEffect(() => {
    if (!pendingPlanningReference || session?.id !== pendingPlanningReference.sid) return;
    showReference(pendingPlanningReference.requirementId ?? null, pendingPlanningReference.draftId);
    setPendingPlanningReference(null);
  }, [pendingPlanningReference, session?.id]);

  function showReference(value: string | null, draftId?: string, view?: SpecReference['view']) {
    setShowWorking(false);
    setItemRef({ value, draftId, view });
    showSpec();
  }

  function openWorking(id: string | null = null) {
    setShowWorking(true);
    setWorkingRef({ id });
    setSpecVisibility(false);
  }

  async function write<T>(path: string, body: object, onResult: (result: T) => void, ignoreError: (cause: unknown) => boolean = () => false) {
    if (writing.current) return;
    const token = Symbol();
    writing.current = token;
    setBusy(true);
    setError('');
    setFindings([]);
    // A status refresh can advance the versions while an interaction response is lost.
    // Retry the original request with its original versions and idempotency key.
    const identity = path.endsWith('/interactions')
      ? { ...body, expected_state_version: undefined, expected_input_version: undefined } : body;
    const signature = JSON.stringify([path, identity]);
    const request = pending.current.get(signature) ?? { key: crypto.randomUUID(), body };
    pending.current.set(signature, request);
    try {
      const result = await api<T>(path, request.body, request.key);
      if (writing.current === token) {
        pending.current.delete(signature);
        onResult(result);
      }
    } catch (cause) {
      if (cause instanceof ApiError && cause.status < 500) pending.current.delete(signature);
      if (writing.current !== token || ignoreError(cause)) return;
      if (cause instanceof ApiError && (cause.code === 'REVISION_CONFLICT' || cause.status === 409)) await refresh.current();
      if (writing.current !== token) return;
      if (path.endsWith('/confirm') && (!(cause instanceof ApiError) || cause.status >= 500)) {
        try {
          const next = await api<Session>(discussionPath(session!.id));
          if (writing.current !== token) return;
          setSession(old => old && old.state_version > next.state_version ? old : next);
          if (next.status === 'completed' && next.drafts.some(d => d.signed && d.draft_id === activeDraft?.draft_id)) {
            pending.current.delete(signature);
            await refresh.current();
            return;
          }
        } catch { /* Preserve the original request key until the receipt is known. */ }
      }
      if (writing.current !== token) return;
      setError(cause instanceof ApiError && cause.status === 409 && revision
        ? '修订基线已变化，意见已保留。请核对当前稿后重新提交。' : describeError(cause));
      if (path.endsWith('/interactions')) requestAnimationFrame(() => composer.current?.focus({ preventScroll: true }));
    } finally {
      if (writing.current === token) {
        writing.current = null;
        setBusy(false);
      }
    }
  }

  async function handSignedSpec(draftId: string) {
    const signal = sessionRead.current?.signal;
    if (!session || !signal || signal.aborted || writing.current || busy) return;
    const token = Symbol();
    writing.current = token;
    setBusy(true); setError('');
    const base = discussionPath(session.id);
    const path = base + '/drafts/' + encodeURIComponent(draftId) + '/engineering-handoff';
    type HandoffStatus = {
      handoff_ready: boolean; report_id: string | null; state_version: number; local_project_id?: string;
      spec_revision?: number; submissions: { status: string }[]; blockers: { description: string }[];
    };
    try {
      let status = await api<HandoffStatus>(path, undefined, undefined, signal);
      if (signal.aborted) return;
      if (status.submissions.some(row => row.status === 'SUCCEEDED')) { openPlanning(draftId); return; }
      if (!status.handoff_ready && !status.report_id) {
        await api(base + '/spec-gaps', {
          kind: 'candidate', depth: 'handoff_ready', automatic: true, semantic: false, expected_state_version: status.state_version,
        }, crypto.randomUUID(), signal);
        if (signal.aborted) return;
        status = await api<HandoffStatus>(path, undefined, undefined, signal);
        if (signal.aborted) return;
      }
      if (status.local_project_id !== projectId || !status.spec_revision || !status.handoff_ready) {
        throw new Error(status.blockers[0]?.description ?? '此签收规格尚未通过工程交接检查。');
      }
      const result = await api<{ submission: { status: string } }>(path, {
        action: 'submit', expected_state_version: status.state_version, report_id: status.report_id,
        project_id: projectId, expected_revision: status.spec_revision - 1,
      }, crypto.randomUUID(), signal);
      if (signal.aborted) return;
      if (result.submission.status !== 'SUCCEEDED') throw new Error('规格交接尚未完成，请查看工程交接回执。');
      openPlanning(draftId);
    } catch (cause) {
      if (signal.aborted) return;
      showReference(null, draftId);
      setEngineeringCheck(value => value + 1);
      setError(describeError(cause));
    } finally {
      if (writing.current === token) {
        writing.current = null;
        if (!signal.aborted) setBusy(false);
      }
    }
  }

  async function create() {
    if (creatingDiscussion.current || writing.current) return;
    creatingDiscussion.current = true;
    setCreating(true);
    setError('');
    try {
      await write<Session>(`/projects/${encodeURIComponent(projectId)}/discussions`, { idea: idea.trim() }, (next) => {
        setSession(next);
        setId(next.id);
        unavailableId.current = null;
        setIdea('');
        setReadError('');
        saveStorage(sessionKey, next.id);
      });
    } catch (cause) {
      setError(describeError(cause));
    } finally {
      creatingDiscussion.current = false;
      setCreating(false);
    }
  }

  function command(endpoint: string, body: object, success?: () => void) {
    if (!session || busy || writing.current) return;
    void write<Decision>(discussionPath(session.id) + endpoint, { ...body, expected_state_version: session.state_version }, (result) => {
      if (result.session) {
        const next = result.session;
        setSession((current) => current && current.state_version > next.state_version ? current : next);
      }
      if (!result.decision.ok) {
        setError(result.decision.message || result.decision.code);
        setFindings(result.result?.findings ?? []);
        if (endpoint === '/interactions') requestAnimationFrame(() => composer.current?.focus({ preventScroll: true }));
        return;
      }
      if ('type' in body && body.type === 'retry') setTasks(result.tasks ?? []);
      else if (result.tasks?.length) setTasks(result.tasks);
      else if ('payload' in body && body.payload && typeof body.payload === 'object' && 'task_id' in body.payload) {
        const taskId = body.payload.task_id;
        setTasks((current) => current.filter((task) => task.task_id !== taskId));
      }
      if (result.handoff) setHandoff(result.handoff);
      success?.();
      void refresh.current();
    });
  }

  async function runImpact(changeId: string, scope: ChangeScope, supplement = '') {
    if (!session || writing.current) return;
    setAnalyzingChange(changeId);
    let next: ImpactReport | undefined;
    try {
      await write<ImpactReport>(discussionPath(session.id) + `/changes/${changeId}/impact`, {
        expected_state_version: session.state_version, requested_scope: scope, supplement,
      }, report => {
        if (!publicationBlock && canPreparePreview(report)) next = report;
      }, () => canceledAnalyses.current.has(changeId));
      if (canceledAnalyses.current.has(changeId)) next = undefined;
    } finally {
      setAnalyzingChange(current => current === changeId ? undefined : current);
      canceledAnalyses.current.delete(changeId);
      setImpactRefresh(value => value + 1);
    }
    if (next) await preparePreview(next);
  }

  // Chain only fresh responses to a user action. A reload must never replay generation or apply edits.
  async function preparePreview(report: ImpactReport, constraintIds?: string[]) {
    if (!session || writing.current || publicationBlock || report.session_id !== session.id) return;
    const path = discussionPath(session.id) + `/changes/${report.change_id}`;
    const version = { expected_state_version: session.state_version };
    let confirmed = false;
    setPreviewingChange(report.change_id);
    try {
      await write<ImpactReport>(path + `/impact/${report.report_id}/actions`, {
        ...version, action: 'confirm', ...(constraintIds ? { approve_constraint_ids: constraintIds } : {}),
      }, result => {
        confirmed = result.analysis_status === 'confirmed' && result.report_id === report.report_id;
        setImpactRefresh(value => value + 1);
      });
      if (confirmed) {
        await write(path + '/patches/generate', version, () => {}, cause =>
          cause instanceof ApiError && cause.status === 409 &&
          /^(task_failed|needs_user|needs_evidence|no_effective_changes|budget_exhausted|competing_patches|FULL_DISCUSSION)$/.test(cause.message));
      }
    } finally {
      setPreviewingChange(current => current === report.change_id ? undefined : current);
      setImpactRefresh(value => value + 1);
    }
  }

  async function prepareImpact(description: string, scope: ChangeScope, kind: 'working_draft' | 'candidate',
    source: Exclude<ImpactProposal['source'], 'execution_feedback'>, sourceSeqs: number[], supplement = '', afterPrepare?: () => void,
    reviewId?: string, itemId?: string) {
    if (!session) return;
    const draft = kind === 'working_draft' ? session.initial_draft : session.active_draft;
    const revision = kind === 'working_draft' ? session.initial_draft?.revision : session.active_draft?.version;
    if (!draft || revision === undefined) return;
    let proposalId: string | undefined;
    await write<ImpactProposal>(discussionPath(session.id) + '/changes', {
      source, description, scope, target: { kind, ...(itemId ? { item_id: itemId } : {}) }, base_draft_id: draft.draft_id, base_revision: revision,
      input_version: session.input_version, expected_state_version: session.state_version,
      analysis_required: true, source_seqs: sourceSeqs, ...(reviewId ? { review_id: reviewId } : {}),
    }, proposal => {
      proposalId = proposal.change_id;
      setImpactRefresh(value => value + 1);
      afterPrepare?.();
    });
    if (proposalId) await runImpact(proposalId, scope, supplement);
  }

  function commandImpact(proposal: ImpactProposal, report: ImpactReport | undefined, action: 'confirm' | 'cancel',
    constraintIds?: string[]) {
    if (!session) return;
    const path = discussionPath(session.id) + `/changes/${proposal.change_id}`;
    const refreshImpact = () => setImpactRefresh(value => value + 1);
    if (action === 'confirm' && report) {
      void preparePreview(report, constraintIds);
      return;
    }
    if (action === 'cancel' && analyzingChange === proposal.change_id) {
      if (canceledAnalyses.current.has(proposal.change_id)) return;
      canceledAnalyses.current.add(proposal.change_id);
      // Withdraw the proposal itself so a result racing the cancellation cannot become actionable.
      void api(path + '/actions', { action: 'withdraw', expected_state_version: session.state_version }, crypto.randomUUID())
        .then(refreshImpact).catch(cause => {
          canceledAnalyses.current.delete(proposal.change_id);
          setError(describeError(cause));
          refreshImpact();
        });
      return;
    }
    void write(path + (report ? `/impact/${report.report_id}/actions` : '/actions'), {
      action: report ? action : 'withdraw', expected_state_version: session.state_version,
      ...(constraintIds ? { approve_constraint_ids: constraintIds } : {}),
    }, refreshImpact);
  }

  function act(type: Action, data: object = {}, success?: () => void) {
    command('/actions', { type, payload: data }, success);
  }

  function locate(seq: number, align: ScrollLogicalPosition = 'nearest') {
    setHighlight(seq);
    shouldScroll.current = false;
    const round = rounds.find(group => group.messages.some(message => message.seq === seq));
    if (round && !primaryMessages.has(seq)) {
      setExpandedRounds(previous => new Set(previous).add(round.key));
    }
    requestAnimationFrame(() => {
      const target = document.getElementById(`message-${seq}`);
      let ancestor = target?.parentElement;
      while (ancestor && ancestor !== thread.current) {
        if (ancestor instanceof HTMLDetailsElement) ancestor.open = true;
        ancestor = ancestor.parentElement;
      }
      target?.focus({ preventScroll: true });
      target?.scrollIntoView({ block: align });
    });
  }

  function changeReadingMode(next: DisplayMode) {
    const list = thread.current;
    if (list && !isAtThreadBottom(list)) {
      const top = list.getBoundingClientRect().top;
      const anchor = Array.from(list.querySelectorAll<HTMLElement>('[id^="message-"]')).find(element =>
        element.getClientRects().length && element.getBoundingClientRect().bottom > top);
      const offset = anchor ? anchor.getBoundingClientRect().top - top : 0;
      shouldScroll.current = false;
      if (anchor) requestAnimationFrame(() => {
        const target = anchor.getClientRects().length ? anchor : anchor.closest('.discussion-round')?.querySelector('summary');
        if (target) list.scrollTop += target.getBoundingClientRect().top - list.getBoundingClientRect().top - offset;
      });
    }
    setMode(next);
    saveStorage(displayModeKey, next);
  }

  function specVersionFor(message: Message) {
    const review = reviewsByMessage.get(message.seq);
    if (review) return review.draft_id;
    const directed = session?.directed_tasks?.find(task => task.interaction_id === message.interaction_id
      && (task.result_message_seq === message.seq || task.focus_seq === message.seq));
    if (directed?.draft_id) return directed.draft_id;
    const frozen = message.kind === 'draft' && message.role === 'host' ? /^候选稿 v(\d+) 已冻结送审$/.exec(message.text) : null;
    return frozen ? session?.drafts.find(draft => draft.version === Number(frozen[1]) &&
      (message.input_version === undefined || draft.input_version === message.input_version))?.draft_id : undefined;
  }

  function showMessageRequirement(value: string, message: Message) {
    const draftId = specVersionFor(message);
    if (draftId) showReference(value, draftId);
    else {
      setShowWorking(false);
      setItemRef({ value, unavailable: true });
      showSpec();
    }
  }

  function sourceLabel(seq: number) {
    const author = messageAuthors.get(seq);
    return author ? `${author} #${seq}` : `#${seq}`;
  }

  function messageReferences(message: Message, exclude?: number, includeIssues = true) {
    const sources = [...new Set([...(message.source_seqs ?? []), ...(message.reply_to_seq ? [message.reply_to_seq] : [])])]
      .filter((seq) => seq !== exclude);
    if (!sources.length && !message.item_refs?.length && !(includeIssues && message.issue_ids?.length)) return null;
    return <div className="references message-source-links">
      {sources.map((seq) => <button key={seq} onClick={() => locate(seq)} aria-label={`定位消息 ${seq} · ${sourceLabel(seq)}`}>{sourceLabel(seq)}</button>)}
      {message.item_refs?.map((item) => <button key={item} onClick={() => showMessageRequirement(item, message)}>{item}</button>)}
      {includeIssues && message.issue_ids?.map((issue) => <button key={issue} type="button" onClick={() => setSelectedIssue(issue)}>{issue}</button>)}
    </div>;
  }

  function revealSources(seq: number) {
    const links = document.getElementById(`message-${seq}`)?.querySelector('.message-source-links');
    const disclosure = links?.closest('details');
    if (disclosure) disclosure.open = true;
    links?.querySelector('button')?.focus();
  }

  function jumpToRound(seq: number) {
    locate(seq, 'start');
  }

  function jumpToBottom() {
    const list = thread.current;
    if (!list) return;
    shouldScroll.current = true;
    list.scrollTop = list.scrollHeight;
    list.focus({ preventScroll: true });
    updateThreadPosition(list);
  }

  function editAction(type: Action | '', task?: Task) {
    setAction(type);
    setPayload(type === 'submit_agenda'
      ? JSON.stringify({ summary: '', items: [{ topic_id: 'T1', title: '', question: '' }] }, null, 2)
      : type === 'submit_review' && session?.active_draft
        ? JSON.stringify({ review_id: crypto.randomUUID(), session_id: session.id, draft_id: session.active_draft.draft_id,
          input_version: session.input_version, verdict: 'pass', findings: [] }, null, 2)
        : task ? JSON.stringify({ ...task, text: '' }, null, 2)
          : type === 'propose' ? JSON.stringify({ action: 'submit_draft', reason: '' }, null, 2)
            : type === 'abandon_task' ? JSON.stringify({ task_id: '', reason: '' }, null, 2) : '{}');
  }

  const terminal = session?.status === 'completed' || session?.status === 'canceled';
  const paused = session?.status === 'paused';
  const beginReply = useCallback((seq: number) => {
    setReply(seq);
    setAnalysisRole('');
    setDirectedContext(emptyContext);
    setRevision(null);
    setInteractionMode('question');
    composer.current?.focus({ preventScroll: true });
  }, []);
  const replyButton = useCallback((seq: number) => session && !terminal && !paused ?
    <button type="button" disabled={busy} onClick={() => beginReply(seq)}>回复 #{seq}</button>
    : null, [!!session, terminal, paused, busy, beginReply]);
  const supersededAnswers = new Set(session?.superseded_answer_seqs ?? []);
  const promptsBySeq = useMemo(() => new Set(messages.filter(message => message.kind === 'clarification')
    .map(message => message.seq)), [messages]);
  const latestAnswers = new Map<number, Message>();
  for (const message of messages) {
    if (message.role === 'user' && message.kind === 'user_input' && message.substantive !== false && message.reply_to_seq !== null
        && promptsBySeq.has(message.reply_to_seq)) latestAnswers.set(message.reply_to_seq, message);
  }
  const editableAnswers = session?.superseded_answer_seqs && !terminal && !paused
    ? [...latestAnswers.values()].filter((message) => !supersededAnswers.has(message.seq)) : [];
  const editMessage = editableAnswers.find((message) => message.seq === answerToEdit);
  const clarificationAnswers = useMemo(() => {
    const records = new Map<number, ClarificationAnswer[]>();
    for (const message of messages) {
      if (message.role !== 'user') continue;
      const saved = message.clarification_answers?.length ? message.clarification_answers : session?.clarification_answers?.[message.seq];
      const answers = saved?.length ? saved : message.reply_to_seq != null && promptsBySeq.has(message.reply_to_seq)
        ? legacyClarificationAnswers(message.text) : [];
      if (answers.length) records.set(message.seq, answers);
    }
    return records;
  }, [messages, session?.clarification_answers, promptsBySeq]);
  const editAnswers = editMessage ? clarificationAnswers.get(editMessage.seq) ??
    [{ question: '你想补充什么？', answer: editMessage.text, options: [] }] : [];

  function reanswer(seq: number) {
    setError('');
    setAnswerToEdit(seq);
    requestAnimationFrame(() => {
      const heading = document.querySelector<HTMLElement>('#clarification-edit h2');
      heading?.focus({ preventScroll: true });
      heading?.scrollIntoView({ block: 'nearest' });
    });
  }
  const currentTasks = session ? (session.pending_tasks ?? tasks).filter((task) => task.input_version === session.input_version && task.round_no === session.round_no) : [];
  const selectedTask = taskSelection?.task ?? currentTasks.find(task => task.role === taskSelection?.role);
  const selectedMember = session && taskSelection ? agentTeam(session).find(person => person.role === taskSelection.role) : undefined;
  const selectedDirected = selectedTask ? undefined : selectedMember?.directed;
  const selectedDirectedIsActive = selectedDirected && ['RUNNING', 'QUEUED', 'CANCELING'].includes(selectedDirected.execution_status);
  const selectedPerson = selectedTask ? session?.participants.find(person => person.role === taskSelection?.role) : selectedMember;
  const relatedMessages = taskSelection ? messages.filter(message => selectedTask
    ? message.task_id === selectedTask.task_id || selectedTask.message_seqs?.includes(message.seq)
    : selectedDirected ? [selectedDirected.focus_seq, selectedDirected.result_message_seq].includes(message.seq)
      : message.role === taskSelection.role).slice(-4).reverse() : [];
  const activeDraft = session?.active_draft;
  const artifact = discussionArtifact(session);
  const workingDraftSeq = session?.initial_draft?.discussion_seq;
  const hasDraftAnchor = workingDraftSeq != null && rounds.some(round =>
    round.entries.some(entry => entry.type !== 'Progress' && entry.message.seq === workingDraftSeq));
  const currentReview = reviews?.filter((review) => review.draft_id === activeDraft?.draft_id).at(-1);
  const [readingHistory, setReadingHistory] = useState(false);
  const readiness = session?.signoff_readiness;
  const newBlockers = readiness?.blockers.filter(b => b.repair?.stage === 'new').length ?? 0;
  const repairLabels = {
    new: '本版新增，待分派',
    pending: '待责任角色整改',
    missing_target: '原需求去向不明，请先核实删除或合并关系',
    unchanged: '目标条款未改，需补充修订或核实原文是否已满足',
    missing_proof: '已回应，规格缺少能证明整改的条文或来源',
    review_open: '已有整改依据，独立评审仍未通过',
  };
  const mismatch = !!readiness && (readiness.draft_id !== activeDraft?.draft_id ||
    readiness.state_version !== session?.state_version || readiness.input_version !== session?.input_version ||
    readiness.review_id !== (currentReview?.review_id ?? null));
  useEffect(() => { if (mismatch) void refresh.current(); }, [mismatch, session?.id, session?.state_version]);
  const canConfirm = readiness ? !mismatch && readiness.can_sign && readiness.next_action === 'sign'
    && session?.status === 'awaiting_confirmation' : session?.status === 'awaiting_confirmation' && activeDraft != null
    && (activeDraft.review_verdict === 'pass' || activeDraft.review_verdict === 'revise')
    && activeDraft.delivery_status === 'ready' && !!currentReview
    && !currentReview?.findings.some(item => item.severity === 'blocking')
    && activeDraft.input_version === session.input_version;
  const canRevise = canConfirm || (readiness ? !mismatch && readiness.next_action === 'revise' : (session?.status === 'awaiting_confirmation' && activeDraft?.review_verdict === 'revise'
    && activeDraft.input_version === session.input_version));
  const currentReviewSeq = activeDraft && (canRevise || session?.status === 'completed')
    ? [...reviewsByMessage].find(([, review]) => review === currentReview)?.[0] : undefined;
  const canReopen = session?.status === 'completed' && activeDraft != null;
  const revisionDraft = revision?.draftId === activeDraft?.draft_id ? revision : null;
  const reopening = canReopen && !!revisionDraft?.reopen;
  const availableAnalysis = !!session && session.agent_mode !== 'off' && currentTasks.length === 0 &&
    (session.status === 'awaiting_confirmation' ||
      (session.status === 'discussing' && session.waiting_for === 'host_decision'));
  const availableQuestion = availableAnalysis || (!!session && session.agent_mode !== 'off' &&
    session.status === 'discussing' && session.waiting_for === 'role_results' &&
    ['statements', 'challenge', 'responses'].includes(session.phase ?? '') &&
    !currentTasks.some((task) => task.focus_seq != null));
  const isDirected = Object.hasOwn(directedLabels, interactionMode);
  const needsRole = ['ask_agent', 'focused_analysis', 'compare_options'].includes(interactionMode);
  const optionalRole = interactionMode === 'request_second_opinion';
  const compares = interactionMode === 'compare_options';
  const changingRequirements = interactionMode === 'requirement_change';
  const directedRoles = session?.directed_roles ?? [];
  const referencedMessage = messages.find((message) => message.seq === reply);
  const participantIds = new Set(session?.participants.map((person) => person.role));
  const allowedRoles = selectableRoles(directedRoles, participantIds, analysisRole, optionalRole, referencedMessage?.role);
  const selectedRole = allowedRoles.find((role) => role.role === analysisRole);
  const directedById = new Map(session?.directed_tasks?.map((task) => [task.interaction_id, task]));
  const activeWork = session?.initial_draft;
  const impactDraft = activeDraft && activeDraft.input_version === session?.input_version && (!showWorking || canReopen) ? 'candidate'
    : activeWork && activeWork.input_version === session?.input_version ? 'working_draft' : undefined;
  const draftVersion = directedContext.draft === activeDraft?.draft_id ? activeDraft?.version
    : directedContext.draft === activeWork?.draft_id ? activeWork?.revision ?? 1 : undefined;
  const effectiveTopic = directedContext.topic
    || session?.open_issues.find(issue => issue.issue_id === directedContext.issue)?.topic_id
    || (directedContext.issue ? session?.topic_id : referencedMessage?.topic_id) || session?.topic_id;
  const scorecard = session?.scorecard;
  const hasComparisonScorecard = !!scorecard && scorecard.input_version === session?.input_version
    && scorecard.topic_id === effectiveTopic && scorecard.options.length >= 2 && scorecard.options.length <= 8;
  const comparison = comparisonOptions(optionText, hasComparisonScorecard);
  const sendAllowed = isDirected
    ? directedRoles.length > 0 && (!needsRole || !!selectedRole) && (!optionalRole || reply != null)
      && (!compares || comparison.valid)
    : changingRequirements || availableQuestion;
  const contextChoices: (Command & { locate?: () => void })[] = [];
  function contextOption(group: string, field: 'topic' | 'issue' | 'item' | 'draft', id: string, label: string,
    parentDraft?: string, issueTopic?: string) {
    const selected = directedContext[field] === id && (!parentDraft || directedContext.draft === parentDraft);
    const targetDraft = parentDraft ?? (field === 'draft' ? id : undefined);
    const revision = targetDraft === activeDraft?.draft_id ? activeDraft?.version
      : targetDraft === activeWork?.draft_id ? activeWork?.revision ?? 1 : undefined;
    const topicMessage = field === 'topic' ? messages.find(message => message.topic_id === id) : undefined;
    const jump = field === 'issue' ? group === '评审意见'
      ? currentReviewSeq === undefined ? undefined : () => locate(currentReviewSeq)
      : () => setSelectedIssue(id)
      : topicMessage ? () => locate(topicMessage.seq)
        : targetDraft && targetDraft === activeDraft?.draft_id ? () => showReference(field === 'item' ? id : null, targetDraft)
          : targetDraft && targetDraft === activeWork?.draft_id ? () => openWorking(field === 'item' ? id : null) : undefined;
    contextChoices.push({ id: [field, parentDraft, id].join('/'), label, group, selected, locate: jump, run: () => {
      if (!session) return;
      const draft = !selected && targetDraft && revision !== undefined ? { id: targetDraft, revision } : undefined;
      setDirectedContext(previous => selectContext(previous.inputVersion === session.input_version ? previous : emptyContext,
        field, selected ? '' : id, session.input_version, draft, issueTopic));
      composer.current?.focus({ preventScroll: true });
    } });
  }
  if (session && !changingRequirements) {
    if (session.topic_id && (isDirected || !referencedMessage?.topic_id || session.topic_id === referencedMessage.topic_id)) {
      contextOption('议题', 'topic', session.topic_id,
        session.topic_id + (session.scorecard?.topic_id === session.topic_id ? ' · 当前评分议题' : ' · 当前议题'));
    }
    if (isDirected) {
      for (const issue of session.open_issues) {
        if (issue.input_version !== undefined && issue.input_version !== session.input_version) continue;
        contextOption('待解决问题', 'issue', issue.issue_id, `${issue.issue_id} · ${issue.summary}`, undefined, issue.topic_id);
      }
      const review = session.reviews.filter(item => item.draft_id === activeDraft?.draft_id).at(-1);
      if (activeDraft?.input_version === session.input_version) {
        const issueIds = new Set(session.open_issues.map(issue => issue.issue_id));
        for (const finding of review?.findings ?? []) {
          if (finding.finding_id && !issueIds.has(finding.finding_id)) {
            contextOption('评审意见', 'issue', finding.finding_id, finding.summary || finding.finding_id, undefined, session.topic_id ?? undefined);
          }
        }
      }
    }
    if (activeWork?.input_version === session.input_version) {
      contextOption('工作草稿', 'draft', activeWork.draft_id, `工作草稿 v${activeWork.revision ?? 1}`);
      const content = activeWork.working_draft?.content;
      if (content && isDirected) {
        for (const module of content.modules) contextOption('工作草稿条目', 'item', module.id, module.name, activeWork.draft_id);
        const entries = [...(content.positioning ? [content.positioning] : []), ...content.goals, ...content.actors,
          ...content.scenarios, ...content.business_flows, ...content.boundaries, ...content.assumptions, ...content.risks,
          ...content.constraints, ...content.scope_in, ...content.scope_out, ...content.external_dependencies, ...content.suggestions];
        for (const entry of entries) contextOption('工作草稿条目', 'item', entry.id, entry.text, activeWork.draft_id);
        for (const question of content.open_questions) contextOption('工作草稿条目', 'item', question.question_id, question.question, activeWork.draft_id);
      }
    }
    if (activeDraft?.input_version === session.input_version) {
      contextOption('候选规格', 'draft', activeDraft.draft_id, `候选稿 v${activeDraft.version}`);
      if (isDirected) for (const req of activeDraft.content.requirements ?? []) {
        contextOption('候选稿需求', 'item', req.id, `${req.id} · ${req.text}`, activeDraft.draft_id);
      }
      if (isDirected && activeDraft.based_on_working_draft_id === activeWork?.draft_id) {
        for (const module of activeWork?.working_draft?.content.modules ?? []) {
          contextOption('候选稿模块', 'item', module.id, module.name, activeDraft.draft_id);
        }
      }
    }
  }
  const selectedContext = contextChoices.filter(choice => choice.selected);
  function renderContextChip(choice: typeof contextChoices[number]) {
    return <span className="composer-attachment" key={choice.id}>
      {choice.locate
        ? <button type="button" className="quiet-control composer-attachment-label" onClick={choice.locate} title={choice.label}>{choice.label}</button>
        : <span className="composer-attachment-label" title={choice.label}>{choice.label}</span>}
      <button type="button" className="quiet-control" aria-label={`移除${choice.label}`} disabled={busy}
        onClick={() => { choice.run(); composer.current?.focus({ preventScroll: true }); }}>×</button>
    </span>;
  }

  const activeContext = !!(directedContext.draft || directedContext.topic || directedContext.issue || directedContext.item);
  const staleReply = reply !== null && (!referencedMessage || supersededAnswers.has(reply) ||
    (referencedMessage.input_version !== undefined && referencedMessage.input_version !== session?.input_version));
  const staleContext = !changingRequirements && (staleReply || (
    (activeContext && directedContext.inputVersion !== session?.input_version)
    || (!!directedContext.draft && (draftVersion === undefined || draftVersion !== directedContext.revision))
    || (!!directedContext.topic && !selectedContext.some(choice => choice.id.startsWith('topic/')))
    || (isDirected && !!directedContext.issue && !selectedContext.some(choice => choice.id.startsWith('issue/')))
    || (isDirected && !!directedContext.item && !selectedContext.some(choice => choice.id.startsWith('item/')))));
  const revisionTarget = revisionDraft && (canRevise || reopening) ? activeDraft : null;
  const revisionText = revisionDraft?.text ?? '';
  const collectedReason = revisionReason(revisionText, revisionDraft?.notes ?? []);
  const staleRevision = !!revision && (!revisionTarget || revision.inputVersion !== session?.input_version || revision.version !== revisionTarget.version);
  const proposalForRevision = revisionProposal(activeDraft?.review_verdict, currentReview?.review_id, reopening, collectedReason);
  const canUseReviewReasons = proposalForRevision?.source === 'review_remediation';

  function cancelDiscussion() {
    if (window.confirm('取消后，此会话将结束。')) act('cancel');
  }

  function editRevision(next: NonNullable<typeof revision>) {
    savedRevisions.current.set(next.draftId, next);
    setRevision(next);
  }

  function submitRevision(analyze: boolean) {
    if (!revisionTarget || busy || staleRevision || collectedReason.length > 8000 || !proposalForRevision) return;
    const done = () => {
      discardSubmittedNotes(revisionDraft?.notes ?? []);
      savedRevisions.current.delete(revisionTarget.draft_id);
      setRevision(null);
      setImpactRefresh(value => value + 1);
    };
    if (canUseReviewReasons && !analyze) {
      act('require_changes', { draft_id: revisionTarget.draft_id, reason: collectedReason.trim() }, done);
      return;
    }
    void prepareImpact(proposalForRevision.description, 'global', 'candidate', proposalForRevision.source,
      currentReviewSeq === undefined ? [] : [currentReviewSeq], '', done, proposalForRevision.reviewId);
  }

  function openRevision(notes?: RevisionNote[]) {
    if ((!canRevise && !canReopen) || !activeDraft || !session || busy) return;
    const saved = savedRevisions.current.get(activeDraft.draft_id);
    const previous = saved?.version === activeDraft.version && saved.inputVersion === session.input_version ? saved : undefined;
    editRevision({ draftId: activeDraft.draft_id, version: activeDraft.version, inputVersion: session.input_version,
      reviewSeq: currentReviewSeq, text: previous?.text ?? '', reopen: canReopen, notes: notes ?? previous?.notes });
    requestAnimationFrame(() => composer.current?.focus({ preventScroll: true }));
  }

  function askAboutRequirement(item: string, kind: 'ask_agent' | 'focused_analysis' = 'ask_agent') {
    if (!activeDraft || !session || !activeDraft.content.requirements?.some(req => req.id === item)) return;
    setDirectedContext({ ...emptyContext, item, draft: activeDraft.draft_id, revision: activeDraft.version, inputVersion: session.input_version });
    setReply(null);
    setInteractionMode(kind);
    setAnalysisRole('');
    requestAnimationFrame(() => composer.current?.focus());
  }

  function discussModule(item: string, candidate: boolean) {
    const draft = candidate ? activeDraft : activeWork;
    const version = candidate ? activeDraft?.version : activeWork?.revision;
    if (!session || !draft || version === undefined || draft.input_version !== session.input_version) return;
    setDirectedContext({ ...emptyContext, item, draft: draft.draft_id, revision: version, inputVersion: session.input_version });
    setReply(null);
    setInteractionMode('team_delegation');
    setAnalysisRole('');
    requestAnimationFrame(() => composer.current?.focus());
  }

  function editModule(item: string, description: string) {
    if (!activeWork?.working_draft?.content.modules.some(module => module.id === item)) return;
    void prepareImpact(description, 'local', 'working_draft', 'requirement_change', [], '', undefined, undefined, item);
  }

  function collectRevision(notes: RevisionNote[]) {
    if (!activeDraft || !session || notes.some(note => note.session_id !== session.id ||
      note.draft_id !== activeDraft.draft_id || note.base_revision !== activeDraft.version)) return;
    openRevision(notes);
  }

  function beginDirected(kind: DirectedType | 'question', message: Message) {
    if (!session || supersededAnswers.has(message.seq) ||
        (message.input_version !== undefined && message.input_version !== session.input_version)) return;
    if (kind === 'question') {
      beginReply(message.seq);
      return;
    }
    const sender = directedRoles.find(role => role.role === message.role);
    if (kind === 'ask_agent' && !sender) {
      beginReply(message.seq);
      return;
    }
    const task = message.interaction_id ? directedById.get(message.interaction_id) : undefined;
    const previous = task?.execution_status === 'COMPLETED' && task.result_message_seq === message.seq ? task : undefined;
    const reviewDraft = activeDraft && reviewsByMessage.get(message.seq)?.draft_id === activeDraft.draft_id ? activeDraft : undefined;
    const topic = message.topic_id === session.topic_id ? message.topic_id ?? '' : '';
    const issue = previous?.issue_id ?? '';
    const issueIsCurrent = session.open_issues.some(item => item.issue_id === issue && item.input_version === session.input_version)
      || currentReview?.findings.some(finding => finding.finding_id === issue);
    setDirectedContext({ topic: issueIsCurrent ? '' : topic, issue: issueIsCurrent ? issue : '', item: previous?.draft_item_id ?? '',
      draft: previous?.draft_id ?? reviewDraft?.draft_id ?? '', revision: previous?.base_revision ?? reviewDraft?.version,
      inputVersion: session.input_version });
    const role = kind === 'request_second_opinion' || kind === 'team_delegation' ? '' : sender?.role ?? '';
    setInteractionMode(kind);
    setAnalysisRole(role);
    setReply(message.seq);
    setOptionText('');
    setRevision(null);
    requestAnimationFrame(() => composer.current?.focus({ preventScroll: true }));
  }

  function changeInteractionMode(next: UserInteractionType, role = selectedRole?.role ?? '') {
    if (next === 'requirement_change') {
      setAnalysisRole('');
      setReply(null);
      setDirectedContext(emptyContext);
    } else {
      if (next === 'team_delegation' || (next === 'request_second_opinion' && role === referencedMessage?.role)) role = '';
      setAnalysisRole(role);
      if (next === 'question' && !role) setDirectedContext(previous => ({ ...previous, issue: '', item: '' }));
    }
    if (next !== 'compare_options') setOptionText('');
    setInteractionMode(next === 'focused_analysis' ? next : resolveComposerMode(next, role));
    requestAnimationFrame(() => composer.current?.focus({ preventScroll: true }));
  }

  function chooseMention(role: string) {
    changeInteractionMode(interactionMode === 'team_delegation' ? 'focused_analysis' : interactionMode, role);
  }
  const awaitingClarification = session?.status === 'clarifying' && session.waiting_for === 'user_input';
  const clarificationMessage = awaitingClarification ? messages.filter((message) => message.kind === 'clarification'
    && (message.input_version === undefined || message.input_version === session.input_version)).at(-1) : undefined;
  const legacyReview = session?.reviews.at(-1);
  const legacyQuestions = clarificationMessage?.role === 'reviewer' && legacyReview?.verdict === 'needs_input'
    ? legacyReview.findings.find((finding) => finding.finding_id === `${legacyReview.review_id}:questions`)?.summary
    : clarificationMessage?.role === 'host' ? clarificationMessage.text.replace(/^需要用户补充关键事实：/, '') : undefined;
  const clarificationQuestions = session?.clarification?.questions ?? legacyQuestions?.split('；').map((part) => part.trim()).filter(Boolean) ?? [];
  const clarificationSeq = session?.clarification?.message_seq ?? clarificationMessage?.seq ?? null;
  const clarificationKey = awaitingClarification && clarificationQuestions.length
    ? `${session.id}:${session.input_version}:${clarificationSeq ?? 0}` : null;
  const reviewConfirmation = clarificationMessage?.role === 'reviewer' && impactDraft === 'candidate';
  const clarificationForm = session && clarificationKey && <ClarificationForm key={clarificationKey}
    questions={clarificationQuestions} options={session.clarification?.options} details={session.clarification?.details}
    busy={busy} error={error} hidden={!!editMessage} compact={reviewConfirmation}
    onSubmit={(answer, answers) => command('/messages', {
      text: answer, reply_to_seq: clarificationSeq, substantive: true, input_version: session.input_version,
      ...(session.superseded_answer_seqs && clarificationSeq ? { clarification_answers: answers } : {}),
    })} />;
  const versionKey = JSON.stringify([session?.id, activeDraft?.draft_id, session?.input_version, session?.state_version]);
  const engineeringKey = versionKey + ':' + engineeringCheck;
  const engineeringPath = session && activeDraft
    ? discussionPath(session.id) + '/drafts/' + encodeURIComponent(activeDraft.draft_id) + '/engineering-handoff' : '';
  const [snapshot, setSnapshot] = useState<{ key: string; status?: EngineeringStatus; failed?: boolean }>();
  const [preflight, setPreflight] = useState('');
  const latest = useRef('');
  const inFlight = useRef('');
  const eligible = !!canConfirm && !reviewConfirmation && !revisionDraft && !showWorking && !readingHistory;
  useLayoutEffect(() => {
    latest.current = eligible ? engineeringKey : '';
    return () => { latest.current = ''; };
  }, [engineeringKey, eligible]);
  const matches = (value: EngineeringStatus) => value.current && value.draft_id === activeDraft?.draft_id
    && value.input_version === session?.input_version && value.state_version === session?.state_version;
  useEffect(() => {
    if (!engineeringPath || !['awaiting_confirmation', 'completed'].includes(session?.status ?? '')) return;
    const controller = new AbortController();
    void api<EngineeringStatus>(engineeringPath, undefined, undefined, controller.signal).then(status => {
      if (controller.signal.aborted || inFlight.current === engineeringKey) return;
      if (!matches(status)) {
        if (session?.status === 'completed') setSnapshot({ key: engineeringKey, failed: true });
        return;
      }
      setSnapshot(old => old?.key === engineeringKey ? old : { key: engineeringKey, status });
    }).catch(() => {
      if (!controller.signal.aborted && session?.status === 'completed')
        setSnapshot({ key: engineeringKey, failed: true });
    });
    return () => controller.abort();
  }, [engineeringPath, engineeringKey, session?.status]);
  const engineering = snapshot?.key === engineeringKey ? snapshot.status : undefined;
  const gate = reviewGate(!!canConfirm, engineering, snapshot?.key === engineeringKey && !!snapshot.failed);
  if (gate.label && readiness?.advisory_count) gate.title += ` · 另有 ${readiness.advisory_count} 条改进建议`;
  const inspecting = preflight === engineeringKey;
  async function checkBeforeSign(sign: boolean) {
    const signal = sessionRead.current?.signal;
    if (!session || !activeDraft || !signal || signal.aborted || busy || checkingGaps || writing.current
        || latest.current !== engineeringKey || inFlight.current === engineeringKey) return;
    const valid = () => !signal.aborted && latest.current === engineeringKey;
    inFlight.current = engineeringKey;
    setPreflight(engineeringKey);
    try {
      let status = engineering;
      if (!gate.only || !sign) {
        if (!status?.report_id) {
          const report = await api<{draft_id: string; input_version: number}>(discussionPath(session.id) + '/spec-gaps',
            {kind: 'candidate', depth: 'handoff_ready', automatic: true, semantic: false,
              expected_state_version: session.state_version}, crypto.randomUUID(), signal);
          if (!valid()) return;
          if (report.draft_id !== activeDraft.draft_id || report.input_version !== session.input_version) {
            await refresh.current(); return;
          }
          status = await api<EngineeringStatus>(engineeringPath, undefined, undefined, signal);
          if (!valid()) return;
          if (!matches(status)) { await refresh.current(); return; }
          if (!status.report_id) throw new Error('工程预检未完成');
          setSnapshot({ key: engineeringKey, status });
          setGapRefresh(n => n + 1);
        }
        if (!sign || status.blockers.length || status.signed) return;
      } else if (!window.confirm((gate.failed ? '工程检查结果未知。' : '') +
          '本次只冻结规格，修订并通过工程检查后才能交接。确认仅签收规格？')) return;
      if (valid()) command('/confirm', {
        draft_id: activeDraft.draft_id, input_version: session.input_version, spec_expected_revision: 0,
      });
    } catch (cause) {
      if (!valid()) return;
      if (cause instanceof ApiError && cause.status === 409) { await refresh.current(); return; }
      setSnapshot({key: engineeringKey, failed: true});
    } finally {
      if (inFlight.current === engineeringKey) { inFlight.current = ''; setPreflight(''); }
    }
  }
  const [gapRefresh, setGapRefresh] = useState(0);
  const confirmSpec = eligible && gate.label ? () => void checkBeforeSign(true) : undefined;
  const hostWorking = session?.participants.some((person) => person.role === 'host' && person.status === 'running');
  const waitingForAgenda = session?.waiting_for === 'host_agenda' && !paused;
  const draftProgress = waitingForAgenda ? session?.adaptive_draft : null;
  const draftInterrupted = draftProgress?.status === 'paused';
  const draftBudgetReached = draftProgress?.status === 'blocked' && draftProgress.error !== 'discussion_budget_exhausted';
  const agentsEnabled = session?.agent_mode === 'simulation' || session?.agent_mode === 'real';
  const autoExchange = agentsEnabled && (session?.waiting_for === 'role_results' || session?.waiting_for === 'review' ||
    session?.waiting_for === 'host_decision' || currentTasks.length > 0);
  const isWorkingRole = (role: string) => waitingForAgenda ? role === 'host'
    : session?.waiting_for === 'review' ? role === 'reviewer' : currentTasks.some((task) => task.role === role);
  const agentRunning = hostWorking || session?.participants.some((person) => isWorkingRole(person.role) && person.status === 'running');
  const failedAgent = session?.participants.find((person) => person.status === 'failed' && (
    isWorkingRole(person.role)));
  const resume = { label: '恢复讨论', payload: {} };
  const pendingAnalysis = currentTasks.find((task) => task.focus_seq != null);
  const pendingQuestion = pendingAnalysis && messages.find((message) => message.seq === pendingAnalysis.focus_seq)
    ?.interaction_type === 'question';
  const projectIdea = messages.find((message) => message.kind === 'user_input' && message.substantive !== false)?.text;
  const latestIdea = messages.filter((message) => message.kind === 'user_input' && message.substantive !== false).at(-1)?.text.trim() ?? '';
  const editingAgenda = agendaDraft !== null && agendaDraft.version === session?.input_version;
  const agendaText = editingAgenda ? agendaDraft.text : latestIdea;
  const startDiscussion = () => {
    const question = agendaText.trim();
    if (!question) return;
    act('submit_agenda', {
      summary: question,
      items: [{ topic_id: 'T1', title: question.split(/\r?\n/, 1)[0].slice(0, 80), question }],
    }, () => setAgendaDraft(null));
  };
  const nextStep = paused ? '讨论已暂停' : terminal ? statusLabels[session!.status]
    : session?.awaiting_draft_direction ? '工作草稿已就绪'
    : waitingForAgenda && agentRunning ? '主持人正在生成初稿'
    : draftBudgetReached ? '初稿生成已达到预算上限'
    : draftInterrupted ? '初稿生成已暂停'
    : agentsEnabled && (waitingForAgenda || autoExchange) && failedAgent && !agentRunning ? '有 Agent 执行失败'
      : waitingForAgenda ? (agentsEnabled ? '主持人正在整理议题' : '准备开始讨论')
        : pendingAnalysis && currentTasks.length === 1 ? (pendingQuestion ? '正在回答提问' : '专业 Agent 正在分析')
        : autoExchange ? (session.waiting_for === 'review' ? '独立评审正在检查规格'
          : session.waiting_for === 'host_decision' ? '等待下一步调度'
          : currentTasks.some((task) => task.kind === 'scoring') ? '主持人正在比较备选方案'
            : agentPhaseLabels[session.phase ?? ''] ?? 'Agent 正在处理')
        : session?.status === 'awaiting_confirmation'
          ? (canConfirm ? activeDraft?.review_verdict === 'revise' ? '建议修订，可签收或退回' : '待签收或退回' : '待处理评审问题')
          : session && waitingLabels[session.waiting_for];
  const stopLabels: Record<string, string> = {
    convergence_stalled: '连续两轮评审未改善，自动修订已停止，请整理需求或明确裁决',
    revision_limit: '自动修订已达上限', revision_stalled: '目标内容和证据未改善，自动修订已停止',
    auto_disabled: '自动修订已关闭', missing_role: '缺少负责角色', missing_topic: '缺少修订议题',
    patch_review: '补丁评审后仍需人工处理', manual_revision: '请查看证据并修订',
    invalid_candidate: '请核对当前稿及输入版本', invalid_review: '请核对评审版本与正文',
  };
  const artifactShowsStatus = artifact && !pendingAnalysis &&
    (session?.status === 'completed' || (session?.status === 'awaiting_confirmation' && canConfirm));
  const workingDraftCard = session && (session.initial_draft || session.has_working_draft_history || waitingForAgenda)
    ? <WorkingDraftCard key={session.id} sessionId={session.id} draft={session.initial_draft}
        hasHistory={session.has_working_draft_history} checkpoint={session.working_draft_checkpoint} inputVersion={session.input_version}
        status={workingDraftStatus(session)} locate={locate} open={() => openWorking()}
        modify={session.initial_draft?.input_version === session.input_version && !terminal && !paused && !busy
          ? () => {
            setShowWorking(true);
            setChangeScope('local');
            changeInteractionMode('requirement_change');
          } : undefined}
        enrich={session.awaiting_draft_direction && !paused && !busy && agentsEnabled ? () => act('run_agents') : undefined} />
    : null;

  const draftName = (session?.initial_draft?.input_version === session?.input_version
    ? session?.initial_draft?.content.product_name?.trim() : undefined)
    || (activeDraft?.input_version === session?.input_version ? activeDraft?.content.product_name?.trim() : undefined);
  const projectTitle = id ? sessionTitle(projectIdea ?? (session ? '项目讨论' : '正在打开会话'), draftName)
    : restoring ? '项目历史' : '新建协作';

  return <IssueLinkContext.Provider value={setSelectedIssue}>
    <WorkspaceContent specCollapsed={specCollapsed} style={{
      ...paneCss('--discussion-side-px', contextSize.width), ...paneCss('--discussion-inspector-px', inspectorSize.width),
    }}>
      <ProjectSidebar activeId={id} session={session} statusLabels={statusLabels} roleLabels={roleLabels} busy={busy || creating}
        draftName={draftName}
        resize={contextSize.handle('调整讨论侧栏宽度')}
        activeDiscussion={session?.id === id && session ? {
          id: session.id, project_id: session.project_id, title: projectIdea || '项目讨论',
          status: session.status, round_no: session.round_no, updated_at: '',
        } : undefined}
        onNew={() => {
          if (id || restoring) selectSession(null);
          else requestAnimationFrame(() => projectIdeaField.current?.focus());
        }}
        onOpen={discussion => {
          if (discussion.id === id || discussion.project_id !== projectId) return;
          selectSession(discussion.id);
        }}
        onDelete={async discussion => {
          setBusy(true);
          try {
            await deleteDiscussion(discussion.id);
            if (id === discussion.id) {
              unavailableId.current = id;
              selectSession(null);
              setRestoring(true);
            }
          } finally {
            setBusy(false);
          }
        }}
        onAgent={role => {
          setTaskSelection({ role });
        }}>
        {session && !terminal && !paused && <div className="sidebar-tools">
          {!paused && <details><summary>编排联调</summary>
            <div className="live-form"><p>{agentsEnabled ? '角色任务由 Agent 执行。联调时也可在这里手动提交结果。' : '可在这里手动提交议题和角色结果。'}</p>
              {!session.pending_tasks && <div className="action-row"><button disabled={busy} onClick={() => act('retry')}>读取待处理任务</button></div>}
              {currentTasks.map((task) => <div className="action-row" key={task.task_id}>
                <button aria-haspopup="dialog" onClick={() => setTaskSelection({ role: task.role, task })}>
                  {roleLabels[task.role] ?? task.role} · {taskLabels[task.kind] ?? task.kind}
                </button>
                <button disabled={busy} onClick={() => {
                  const { task_id, session_id, role, kind, input_version, snapshot_ref, round_no, topic_id } = task;
                  editAction('submit_output', { task_id, session_id, role, kind, input_version, snapshot_ref, round_no, topic_id });
                }}>填写结果</button>
              </div>)}
              <form className="live-form" onSubmit={(event) => {
                event.preventDefault();
                if (!action) return;
                let data: unknown;
                try { data = JSON.parse(payload); } catch { setError('请输入合法的 JSON 对象。'); return; }
                if (!data || typeof data !== 'object' || Array.isArray(data)) { setError('请输入合法的 JSON 对象。'); return; }
                act(action, data, () => setAction(''));
              }}>
                <label>联调操作<select value={action} onChange={(event) => editAction(event.target.value as Action | '')}>
                  <option value="">选择操作</option>{defaultActions.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                </select></label>
                {action && <><label>请求内容<textarea className="json-input" rows={7} required value={payload} onChange={(event) => setPayload(event.target.value)} /></label>
                  <button disabled={busy}>提交操作</button></>}
              </form>
            </div>
          </details>}
        </div>}
      </ProjectSidebar>
      <main className="discussion discussion-layout">
        <header className="pane-title">
          <h1 title={projectTitle}>{projectTitle}</h1>
          <div className="pane-actions">
            {(session?.initial_draft || session?.has_working_draft_history) && <button type="button"
              className="pane-draft" aria-label="工作草稿" title="工作草稿" onClick={() => openWorking()}>
              <SidebarIcon kind="file" /><span>工作草稿</span>
            </button>}
            {id && <label className="discussion-mode"><select aria-label="消息展示模式" value={mode}
              onChange={event => changeReadingMode(event.target.value as DisplayMode)}>
              {Object.entries(displayModes).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select></label>}
            <ComposerMenu label="更多操作" placement="auto" disabled={busy} trigger={<SidebarIcon kind="more" />} commands={[
              ...(session && !terminal ? [
                { id: 'progress', label: showProgress ? '收起进度' : '查看进度', run: () => {
                  setShowProgress(!showProgress);
                  if (!showProgress) void refresh.current();
                } },
                { id: 'pause', label: paused ? resume.label : '暂停讨论', run: () => paused ? act('resume', resume.payload) : act('pause') },
                { id: 'cancel', label: '取消讨论', danger: true, run: cancelDiscussion },
              ] : []),
              { id: 'demo', label: '会议室演示', run: openDemo },
            ]} />
            <button type="button" ref={revealSpec} aria-controls="live-spec-panel" aria-expanded={!specCollapsed}
              aria-label={specCollapsed ? '展开规格' : '收起规格'} title={specCollapsed ? '展开规格' : '收起规格'}
              onClick={specCollapsed ? showSpec : collapseSpec}><SidebarIcon kind="spec-panel" /></button>
          </div>
        </header>
        <div className="thread-pane">
          {id && roundStarts.some(([round]) => round > 0) && <nav className="round-nav" aria-label="聊天轮次">
            {roundStarts.map(([round, message]) => {
              const label = round === 0 ? '讨论开场' : `第 ${round} 轮`;
              return <button key={round} type="button" aria-label={`跳到${label}`} title={`${label} · 消息 #${message.seq}`}
                aria-controls="discussion-thread" aria-current={activeRound === round ? 'location' : undefined}
                onClick={() => jumpToRound(message.seq)} />;
            })}
          </nav>}
          <div key={id ?? "new"} ref={thread} id="discussion-thread" data-session-id={id} className="thread" role="region" aria-label="讨论消息" tabIndex={-1}
            onScroll={(event) => {
              const list = event.currentTarget;
              shouldScroll.current = isAtThreadBottom(list);
              updateThreadPosition(list);
            }}>
            {id ? <MessageReferenceContext.Provider value={{
              locate, requirement: showReference, requirements: new Set(activeDraft?.content.requirements?.map(item => item.id)),
              messages: messageAuthors,
            }}>{rounds.map(round => {
              const hiddenCount = round.entries.filter(entry => entry.type !== 'Progress' && !primaryMessages.has(entry.message.seq)
                && entry.message.seq !== workingDraftSeq).length;
              const showAll = expandedRounds.has(round.key);
              const progress = round.entries.filter(entry => entry.type === 'Progress');
              return <details open className="discussion-round" key={round.key}>
                <summary><strong>{round.round ? `第 ${round.round} 轮` : '讨论开场'}</strong>
                  {round.topic && <span>{round.topic}</span>}{mode === 'detailed' && <span>{round.messages.length} 条</span>}
                </summary>
                {mode === 'compact' && hiddenCount > 0 && <button type="button" className="round-more" aria-expanded={showAll}
                  onClick={() => setExpandedRounds(previous => {
                    const next = new Set(previous);
                    if (showAll) next.delete(round.key);
                    else next.add(round.key);
                    return next;
                  })}>{showAll ? '收起其余发言' : `查看其余 ${hiddenCount} 条发言`}</button>}
                {round.entries.map(entry => {
              if (entry.type === 'Progress') return mode === 'detailed' ? <ProgressEvents
                key={entry.messages[0].seq} event={entry} detailed
                author={roleLabels[entry.messages[0].role] ?? entry.messages[0].role} highlight={highlight}
                renderActions={(message) => <>{messageReferences(message)}{replyButton(message.seq)}</>} /> : null;
              const { message } = entry;
              const review = reviewsByMessage.get(message.seq);
              const directedTask = message.interaction_id ? directedById.get(message.interaction_id) : undefined;
              const directedResult = directedTask?.result_message_seq === message.seq;
              const challengeIds = message.kind === 'challenge' && session ? [...new Set([
                ...(message.issue_ids ?? []),
                ...session.open_issues.filter(issue => issue.input_version === message.input_version && issue.source_seqs.includes(message.seq))
                  .map(issue => issue.issue_id),
              ])] : [];
              const peerSource = !directedResult && ['statement', 'response', 'challenge', 'stance'].includes(message.kind)
                ? message.source_seqs?.slice().reverse().find(seq => {
                  const source = messagesBySeq.get(seq);
                  return source && source.role !== message.role && source.role !== 'user'
                    && ['statement', 'response', 'challenge', 'stance'].includes(source.kind);
                }) : undefined;
              const inlineSource = directedResult ? undefined : message.reply_to_seq ?? peerSource;
              const linkedSources = messageReferences(message, directedResult ? directedTask?.focus_seq : inlineSource, !challengeIds.length);
              const showLabel = mode === 'detailed' || supersededAnswers.has(message.seq) || !!message.interaction_type
                || ['decision', 'clarification', 'integration'].includes(message.kind);
              const answers = clarificationAnswers.get(message.seq);
              const questions = message.kind === 'clarification' ? (message.clarification_questions?.length ? message.clarification_questions
                : session?.clarification?.message_seq === message.seq && session.clarification.questions.length ? session.clarification.questions
                  : legacyClarificationQuestions(message.text)) : [];
              return <div className="discussion-entry" key={message.seq} hidden={mode === 'compact' && !showAll &&
                !primaryMessages.has(message.seq) && message.seq !== highlight && message.seq !== workingDraftSeq}><SpeechCard type={entry.type} id={`message-${message.seq}`}
                kind={message.kind} directedResult={directedResult} highlight={highlight === message.seq}>
              <DiscussionAvatar role={message.role} /><div className="message-body">
              <MessageReferenceContext.Provider value={{
                locate, requirement: id => showMessageRequirement(id, message),
                requirements: new Set([...(message.item_refs ?? []), ...(activeDraft?.content.requirements?.map(item => item.id) ?? [])]),
                messages: messageAuthors,
              }}><header>
                {directedRoles.some((role) => role.role === message.role) && !paused
                  ? <button type="button" className="directed-author" disabled={busy} onClick={() => beginDirected('ask_agent', message)}>
                    {roleLabels[message.role] ?? message.role}</button> : <strong>{roleLabels[message.role] ?? message.role}</strong>}
                {showLabel && <span className="event-label">{supersededAnswers.has(message.seq) ? '答案已替换'
                  : directedTask ? (directedResult
                    ? directedTask.interaction_type === 'ask_agent' ? '回答' : '专项分析'
                    : directedLabels[directedTask.interaction_type])
                  : message.interaction_type === 'question' ? (message.role === 'user' ? '提问' : '回答')
                  : message.interaction_type === 'directed_analysis' ? (message.role === 'user' ? '请求分析' : '专项分析')
                  : message.interaction_type === 'requirement_change' ? (message.change_scope === 'local' ? '局部需求修改' : '全局需求变更')
                  : message.substantive === false ? '随手备注' : kindLabels[message.kind] ?? message.kind}</span>}
                <span className="sequence">#{message.seq}</span>
                {editableAnswers.includes(message) && editMessage !== message && <button className="message-edit" disabled={busy}
                  onClick={() => reanswer(message.seq)}>修改回答</button>}
              </header>
                {inlineSource !== undefined && <button type="button" className="thread-reply-link"
                  onClick={() => locate(inlineSource)}>
                  <span aria-hidden="true">↳</span> {message.reply_to_seq != null ? '回复' : '参考'} {sourceLabel(inlineSource)}
                </button>}
                {session && editMessage === message ? <ClarificationForm
                  questions={editAnswers.map((answer) => answer.question)} initialAnswers={editAnswers}
                  options={Object.fromEntries(editAnswers.map((answer) => [answer.question, answer.options]))} busy={busy} error={error}
                  onCancel={() => {
                    setError('');
                    setAnswerToEdit(null);
                    requestAnimationFrame(() => document.querySelector<HTMLButtonElement>(`#message-${message.seq} .message-edit`)?.focus());
                  }}
                  onSubmit={(text, answers) => command('/messages', {
                    text, reply_to_seq: message.reply_to_seq, replaces_answer_seq: message.seq,
                    clarification_answers: answers, substantive: true, input_version: session.input_version,
                  }, () => { setAnswerToEdit(null); shouldScroll.current = true; })} />
                : <>{answers || questions.length
                  ? <ClarificationRecord message={message} questions={questions.length ? questions : undefined} answers={answers} mode={mode} />
                  : review ? <details className="agent-message-details" open={mode === 'detailed' || undefined}>
                    <summary>独立评审记录</summary>
                    <ReviewConclusion review={review} version={session?.drafts.find(d => d.draft_id === review.draft_id)?.version} />
                    {!!review.findings.length && <details className="agent-message-details">
                      <summary>查看评审意见</summary>
                      <ReviewFindings findings={review.findings} locate={locate}
                      requirements={activeDraft?.draft_id === review.draft_id ? activeDraft.content.requirements : undefined}
                      openRequirement={id => showReference(id, review.draft_id)} sourceLabel={sourceLabel} detailed={mode === 'detailed'} />
                    </details>}
                    {mode === 'detailed' && message.plain_summary && message.plain_summary.trim() !== message.text.trim() && <MessageOriginal text={message.plain_summary}
                      label="查看评审摘要" />}
                    <MessageOriginal text={message.text} label="查看完整评审原文"
                      detailed={mode === 'detailed'} />
                    {linkedSources && <details className="agent-message-details" open={mode === 'detailed' || undefined}>
                      <summary>查看引用与依据</summary>{linkedSources}
                    </details>}
                  </details> : challengeIds.length ? <ChallengeIssues ids={challengeIds} active={session?.open_issues}
                    read={readChallengeIssue} openIssue={setSelectedIssue} locate={locate} label={sourceLabel}
                    roleLabels={roleLabels} detailed={mode === 'detailed'}>
                    {complete => <AgentMessageText message={message} mode={mode} important structured={complete} references={linkedSources} />}
                  </ChallengeIssues> : usesAgentPreview(message) ? <AgentMessageText message={message} mode={mode} important={isCriticalMessage(message)}
                    references={linkedSources} />
                    : <DiscussionMessageText text={message.text} />}
                  {!review && !usesAgentPreview(message) && linkedSources &&
                    <details className="agent-message-details" open={mode === 'detailed' || undefined}>
                      <summary>查看引用与依据</summary>{linkedSources}
                    </details>}
                  {review && <div className="references">
                    <button type="button" className="quiet-control" onClick={() => showReference(null, review.draft_id, 'reviews')}>查看该版本评审</button>
                    {(canReopen || canRevise) && message.seq === currentReviewSeq &&
                      <button type="button" disabled={busy} onClick={() => openRevision()}>填写修订意见</button>}
                  </div>}
                  {directedTask && <DirectedTaskState task={directedTask}
                    moduleName={directedTask.draft_id === activeWork?.draft_id ||
                        (directedTask.draft_id === activeDraft?.draft_id && activeDraft?.based_on_working_draft_id === activeWork?.draft_id)
                      ? activeWork?.working_draft?.content.modules.find(item => item.id === directedTask.draft_item_id)?.name
                      : undefined}
                    original={directedTask.result_message_seq === message.seq
                      ? messages.find((item) => item.seq === directedTask.focus_seq) : undefined}
                    role={directedRoles.find((role) => role.role === directedTask.target_role)?.name ?? roleLabels[directedTask.target_role] ?? directedTask.target_role}
                    message={message} busy={busy} allowChanges={!terminal} locate={locate}
                    followUp={paused ? undefined : () => beginDirected('ask_agent', message)} act={(type, payload) =>
                      act(type, { ...payload, expected_input_version: session?.input_version })} />}
                  <DirectedMessageActions message={message} busy={busy || !!terminal || !!paused || supersededAnswers.has(message.seq) ||
                    (message.input_version !== undefined && message.input_version !== session?.input_version)}
                    canAddressAuthor={directedRoles.some((role) => role.role === message.role)}
                    specialists={directedRoles.length > 0 && !terminal && !paused}
                    onSources={linkedSources ? () => revealSources(message.seq) : undefined} begin={beginDirected} />
                </>}
              </MessageReferenceContext.Provider></div></SpeechCard>
              {message.seq === workingDraftSeq && workingDraftCard}
              {message.kind === 'draft' && specVersionFor(message) && specVersionFor(message) !== activeDraft?.draft_id &&
                <div className="references"><button type="button" onClick={() => showReference(null, specVersionFor(message))}>
                  查看此消息关联的历史规格</button></div>}
              </div>;
            })}
              {mode !== 'detailed' && progress.length > 0 && <details className="round-activity">
                <summary>本轮执行记录</summary>
                {progress.map(event => <ProgressEvents key={event.messages[0].seq} event={event} detailed={false}
                  author={roleLabels[event.messages[0].role] ?? event.messages[0].role} highlight={highlight}
                  renderActions={(message) => <>{messageReferences(message)}{replyButton(message.seq)}</>} />)}
              </details>}
            </details>;
            })}
            {!hasDraftAnchor && session && messages.length >= session.last_seq && workingDraftCard}
            </MessageReferenceContext.Provider> : restoring ? (
              readError ? <button onClick={() => void refresh.current()}>重新读取项目历史</button>
                : <p role="status">正在读取项目历史…</p>
            ) : <form className="welcome live-form" onSubmit={(event) => { event.preventDefault(); create(); }}>
              <h2>你想做什么产品？</h2>
              <label>项目想法<textarea ref={projectIdeaField} required maxLength={4000} rows={4} placeholder="例如：做一个内部会议室预约工具，首版支持查空闲和预约。" value={idea} onChange={(event) => setIdea(event.target.value)} /></label>

              <p className="model-disclosure">真实模型模式会将项目输入和任务所需的讨论内容发送给 DeepSeek。请勿填写密钥或未经授权的客户资料。</p>
              <button className="primary" disabled={busy || creating || !idea.trim()}>创建讨论</button>
            </form>}
            {id && !session && !readError && <p role="status">正在恢复讨论…</p>}
            {!reviewConfirmation && clarificationForm}
            {session && activeDraft && <ExecutionFeedback key={session.id} session={session} busy={busy}
              onLinked={() => setImpactRefresh(value => value + 1)} openDraft={id => showReference(null, id)} />}
            {session && impactDraft && (impactDraft === 'candidate' ? activeDraft?.draft_id : activeWork?.working_draft) && <SpecGapCard
              key={`${session.id}:${impactDraft}:${impactDraft === 'candidate' ? activeDraft?.draft_id : activeWork?.draft_id}`} session={session} kind={impactDraft}
              draftId={(impactDraft === 'candidate' ? activeDraft : activeWork)!.draft_id}
              version={impactDraft === 'candidate' ? activeDraft?.version : activeWork?.revision}
              confirmation={reviewConfirmation ? clarificationForm : undefined} confirmationCount={clarificationQuestions.length}
              reviewText={new Map(messages.flatMap(message => {
                const review = reviewsByMessage.get(message.seq);
                return review ? [[review.review_id, message.text] as const] : [];
              }))}
              onChecking={setCheckingGaps} onChecked={() => setEngineeringCheck(value => value + 1)}
              dirtyReview={dirtyReview} gate={impactDraft === 'candidate' ? gate : undefined} retryCheck={() => {
                if (session.status !== 'completed') return void checkBeforeSign(false);
                void refresh.current();
                setEngineeringCheck(value => value + 1);
              }}
              onConfirm={impactDraft === 'candidate' ? confirmSpec : undefined}
              onRevise={impactDraft === 'candidate' && (canRevise || canReopen) ? () => openRevision() : undefined}
              busy={busy || inspecting} roleLabels={roleLabels} locate={locate} onStatus={setGapStatus} externalRefresh={engineeringCheck + gapRefresh}
              onSelected={async proposal => {
                setImpactRefresh(value => value + 1);
                await runImpact(proposal.change_id, proposal.scope);
              }} />}
            {session && artifact && <ArtifactCard event={artifact} open={() => showReference(null, artifact.draft.draft_id)}
              plan={artifact.signed && (artifact.draft.draft_id !== activeDraft?.draft_id || engineering?.handoff_ready)
                ? () => void handSignedSpec(artifact.draft.draft_id) : undefined} />}
            {session && changes && <ChangeGroups groups={changes} render={({ proposal, report }) => {
              return <ChangeImpactCard key={report?.report_id ?? proposal.change_id} proposal={proposal}
                report={report} busy={busy} analyzing={analyzingChange === proposal.change_id}
                previewing={previewingChange === proposal.change_id}
                publicationBlock={publicationBlock} reload={() => { void refresh.current(); setImpactRefresh(v => v + 1); }}
                canRebase={!proposal.enrichment && proposal.source !== 'execution_feedback' && session.status !== 'canceled'
                  && (proposal.target.kind === 'candidate' ? activeDraft?.input_version === session.input_version
                    : activeWork?.input_version === session.input_version)}
                roleLabels={roleLabels} locate={locate}
                objectAction={(objectId, kind) => {
                  if (!report) return undefined;
                  if (proposal.target.kind === 'candidate' && ['requirement', 'nonfunctional_requirement'].includes(kind))
                    return () => showReference(objectId, report.base_draft_id);
                  if (report.base_draft_id === activeWork?.draft_id && (!objectId.startsWith('@') || objectId === '@product_name'))
                    return () => openWorking(objectId === '@product_name' ? null : objectId);
                  return undefined;
                }}
                analyze={(scope, supplement) => {
                  if (proposal.status === 'withdrawn' || report?.analysis_status === 'stale' || report?.analysis_status === 'confirmed') {
                    if (proposal.source === 'execution_feedback') return;
                    const kind = proposal.target.kind === 'input' ? impactDraft : proposal.target.kind;
                    if (!kind) return;
                    if (proposal.source === 'review_remediation') {
                      setError('整改基线已变化，请核对当前稿的评审和原提案，再提交修订意见。');
                      if (canRevise) openRevision();
                      return;
                    }
                    const source = proposal.source;
                    void prepareImpact(proposal.description, scope, kind, source,
                      proposal.source_seqs.filter(seq => !supersededAnswers.has(seq)), supplement,
                      undefined, undefined, proposal.target.item_id ?? undefined);
                  } else void runImpact(proposal.change_id, scope, supplement);
                }}
                command={(action, constraints) => commandImpact(proposal, report, action, constraints)}
                footer={report && ['confirmed', 'stale'].includes(report.analysis_status) && <SpecPatchCard
                  sessionId={session.id} changeId={proposal.change_id} version={session.state_version}
                  confirmed={report.analysis_status === 'confirmed'} busy={busy} locate={locate}
                  refresh={() => { void refresh.current(); setImpactRefresh(value => value + 1); }} />} />;
            }} />}
            {session && activeDraft && !agentRunning && activeDraft.input_version === session.input_version &&
              (session.status === 'awaiting_confirmation' || readiness?.next_action === 'retry_review') &&
              <RequirementConsolidation key={activeDraft.draft_id} draft={activeDraft} busy={busy}
                submit={ids => act('consolidate_requirements', { draft_id: activeDraft.draft_id, ids })} />}
            {session && nextStep && !artifactShowsStatus && !clarificationKey && !editMessage &&
              (!agentRunning || pendingAnalysis || paused || terminal) &&
              <section className="next-step" data-attention={failedAgent ? 'failure' : paused || session.status === 'awaiting_confirmation' ? 'waiting' : undefined} aria-labelledby="next-step-title">
              <div className="next-step-heading"><span className="step-symbol" aria-hidden="true"><SidebarIcon kind={failedAgent ? 'alert' : terminal ? 'check' : agentRunning ? 'progress' : 'clock'} /></span><div>
                <h2 id="next-step-title" role="status">{mismatch ? '版本已变化，正在刷新'
                  : readiness?.next_action === 'retry_review' ? '当前稿已保存，独立评审未完成'
                  : readiness?.stop_reason && session.status === 'awaiting_confirmation'
                    ? `V${activeDraft?.version} 仍有 ${readiness.blockers.length} 项阻断，${stopLabels[readiness.stop_reason] ?? '请查看证据并修订'}`
                    : nextStep}</h2>
                {!mismatch && readiness && readiness.blockers.length > 0 && session.status === 'awaiting_confirmation' &&
                  <details><summary>查看阻断及关闭条件{newBlockers > 0 && ` · 本版新增 ${newBlockers} 项`}</summary><ul>{readiness.blockers.map((b, i) =>
                    <li key={i}>{b.issue_id || b.finding_id} {b.target_item || b.path} · {b.summary}
                      {b.responsible_role && <p>负责角色 · {roleLabels[b.responsible_role] ?? b.responsible_role}</p>}
                      {b.repair && <p>整改进度 · {repairLabels[b.repair.stage]}
                        {b.repair.response_seq && <button type="button" onClick={() => b.repair?.response_seq && locate(b.repair.response_seq)}>
                          角色回应 #{b.repair.response_seq}</button>}</p>}
                      {b.close_condition && <p>关闭条件 · {b.close_condition}</p>}
                      {b.repair?.verification && <p>验证方法 · {b.repair.verification}</p>}
                      {b.source_seqs.map(seq => <button type="button" key={seq} onClick={() => locate(seq)}>依据 #{seq}</button>)}
                    </li>)}</ul></details>}
                {failedAgent?.error_code === 'AGENT_NO_PROGRESS' && <p>这次执行没有推进待处理任务，已停止自动重复调用。</p>}
                {failedAgent?.error_code === 'PROVIDER_CONFIG' && <p>请检查后端的 DeepSeek 密钥和模型名配置。</p>}
                {failedAgent?.error_code === 'insufficient_balance' && <p>DeepSeek 账户余额不足。恢复余额后可继续当前任务。</p>}
                {failedAgent?.error_code === 'invalid_request' && <p>模型服务拒绝了当前请求的格式或参数。</p>}
                {['request_too_large', 'context_exhausted'].includes(failedAgent?.error_code ?? '') && <p>当前任务超出了模型的请求大小或上下文限制。</p>}
                {draftInterrupted && <p>{draftProgress?.error === 'draft_consistency'
                  ? '章节仍有一致性问题。点击「继续生成」可重新生成待修章节，其他已完成章节会保留。'
                  : '生成进度已保存。继续生成会从未完成的部分恢复。'}</p>}
                {draftBudgetReached && <p>已保存生成进度，当前任务无法在剩余额度内继续。</p>}
                {!draftProgress && failedAgent?.error_code === 'output_truncated' && <p>
                  {waitingForAgenda ? '本次初稿输出已截断，当前没有可恢复的章节记录。点击「重试 Agent」重新开始初稿任务。' : '模型输出超过长度上限。'}
                </p>}
                {failedAgent?.diagnostic && <p>{describeAgentDiagnostic(failedAgent.role, failedAgent.diagnostic)}</p>}
                {session.design_progress?.stage === 'module_review' && session.design_progress.status !== 'complete' && <p>
                  模块独立评审
                  {' · '}已保存 {session.design_progress.completed} 项
                  {session.design_progress.status === 'paused' && '，重试会继续未完成项。'}
                </p>}
                {session.waiting_for === 'role_results' && !paused && !autoExchange && <p>收到角色结果后，会显示在讨论中。</p>}
              </div></div>
              {!paused && agentsEnabled && !session.awaiting_draft_direction && (waitingForAgenda || autoExchange) && !agentRunning && !draftBudgetReached && <button disabled={busy} onClick={() => act('run_agents')}>{draftInterrupted ? '继续生成' : failedAgent ? readiness?.next_action === 'retry_review' ? '重试评审' : '重试 Agent' : '继续执行 Agent'}</button>}
              {!paused && pendingAnalysis && <button disabled={busy} onClick={() =>
                act('abandon_task', { task_id: pendingAnalysis.task_id })}>取消问答或分析</button>}
              {readiness?.next_action === 'revise' && canRevise && !revision && !readingHistory && !showWorking &&
                <button disabled={busy} onClick={() => openRevision()}>填写修订意见</button>}
              {session.status === 'awaiting_confirmation' && !artifact && <a href="#live-spec-title" onClick={(event) => { event.preventDefault(); showSpec(); }}>查看待审阅规格</a>}
              {waitingForAgenda && !agentsEnabled && <form className="live-form agenda-form" onSubmit={(event) => {
                event.preventDefault();
                startDiscussion();
              }}>
                {(editingAgenda || !latestIdea) && <label>要讨论什么？<textarea autoFocus={editingAgenda} required rows={2} maxLength={8000}
                  value={agendaText} onChange={(event) => setAgendaDraft({ version: session.input_version, text: event.target.value })} /></label>}
                <div className="action-row">
                  <button className="primary" disabled={busy || !agendaText.trim()}>开始讨论</button>
                  {latestIdea && (editingAgenda
                    ? <button type="button" disabled={busy} onClick={() => setAgendaDraft(null)}>取消修改</button>
                    : <button type="button" disabled={busy} onClick={() => setAgendaDraft({ version: session.input_version, text: latestIdea })}>修改议题</button>)}
                </div>
              </form>}
            </section>}
          </div>
          {id && canJumpToBottom && <button type="button" className="jump-to-bottom" aria-label="跳到最新消息"
            title="跳到最新消息" aria-controls="discussion-thread" onClick={jumpToBottom} />}
        </div>
        {session && <DiscussionActivity key={session.id} session={session} revision={activityRevision} mode={mode}
          labels={{ role: roleLabels, status: participantLabels, task: taskLabels }}
          openRole={(role) => setTaskSelection({ role, task: currentTasks.find((task) => task.role === role) })}
          results={taskResults} locate={locate} />}
        {((error && !clarificationKey && !editMessage) || readError || findings.length > 0) && <div className="error workbench-error" role="alert">
          {error && !clarificationKey && !editMessage && <p>{error}</p>}{readError && <p>{readError} {id && <button onClick={() => void refresh.current()}>重新读取</button>}</p>}
          {findings.length > 0 && <ul>{findings.map((finding, index) => <li key={index}>
            {finding.path ? <button onClick={() => showReference(finding.path!)}>{finding.path}</button> : finding.code} {finding.message}
          </li>)}</ul>}
        </div>}
        {session && (!terminal || revision) && <footer className="workbench-controls">
          <form className={`discussion-composer${!paused ? ' composer-unified' : ''}`} onSubmit={(event) => {
            event.preventDefault();
            if (busy || paused || staleRevision) return;
            if (revisionTarget) {
              submitRevision(false);
              return;
            }
            if (terminal || staleContext || !text.trim() || !sendAllowed) return;
            if (changingRequirements && impactDraft) {
              void prepareImpact(text.trim(), 'local', impactDraft, 'requirement_change', reply === null ? [] : [reply], '', () => {
                setText(''); setReply(null); setOptionText(''); setDirectedContext(emptyContext);
                setInteractionMode('question'); setAnalysisRole('');
              });
              return;
            }
            const interaction: UserInteraction = {
              interaction_type: interactionMode, content: text.trim(), expected_input_version: session.input_version,
              ...(!changingRequirements && reply !== null ? { target_message_seq: reply } : {}),
              ...((needsRole || optionalRole) && selectedRole ? { target_role: selectedRole.role } : {}),
              ...(isDirected && directedContext.issue.trim() ? { issue_id: directedContext.issue.trim() } : {}),
              ...(isDirected && directedContext.item.trim() ? { draft_item_id: directedContext.item.trim() } : {}),
              ...(!changingRequirements && directedContext.topic ? { target_topic_id: directedContext.topic } : {}),
              ...(!changingRequirements && directedContext.draft ? { target_draft_id: directedContext.draft, ...(isDirected ? { base_revision: directedContext.revision } : {}) } : {}),
              ...(compares && comparison.options.length ? { options: comparison.options } : {}),
              ...(changingRequirements ? { change_scope: changeScope } : {}),
            };
            command('/interactions', interaction, () => {
              setText(''); setReply(null); setOptionText(''); setDirectedContext(emptyContext);
              if (changingRequirements || optionalRole || compares || interactionMode === 'team_delegation') {
                setInteractionMode('question');
                setAnalysisRole('');
              }
            });
          }}>
            {revision && !paused ? <div className="agent-composer">
              <div className="composer-contextline revision-context">
                <span><SidebarIcon kind="file" />候选规格 v{revision.version}</span>
                {revision.reviewSeq !== undefined && <button className="quiet-control revision-context-link" type="button"
                  title="定位独立评审" onClick={() => locate(revision.reviewSeq!)}>评审 #{revision.reviewSeq} ↗</button>}
                <button type="button" className="quiet-control revision-close" aria-label="退出修订模式" title="退出修订模式"
                  disabled={busy} onClick={() => { setRevision(null); requestAnimationFrame(() => composer.current?.focus({ preventScroll: true })); }}><SidebarIcon kind="close" /></button>
              </div>
              <ComposerEditor ref={composer} aria-label="修订意见" aria-describedby="revision-impact"
                placeholder={canUseReviewReasons || revision.notes?.length ? '补充修订意见（可选）…' : '说明需要修订的内容…'}
                required={!canUseReviewReasons && !revision.notes?.length} readOnly={busy || staleRevision} value={revision.text}
                onChange={event => editRevision({ ...revision, text: event.target.value })} />
              {!!revision.notes?.length && <details className="composer-collected-notes">
                <summary>随本次提交的条目意见 · {revision.notes.length}</summary>
                <ul>{revision.notes.map(note => <li key={note.requirement_id}>{note.requirement_id} · {note.comment}</li>)}</ul>
                <button type="button" disabled={busy || staleRevision} onClick={() => editRevision({ ...revision, notes: [] })}>取消附带意见</button>
              </details>}
              {collectedReason.length > 8000 && <small role="status">修订理由超过 8000 字，请精简后再提交。</small>}
              <ComposerToolbar action={<button type="submit" className="composer-revision-submit"
                disabled={busy || staleRevision || collectedReason.length > 8000 || !proposalForRevision}>
                {busy ? '提交中…' : canUseReviewReasons ? '提交修订并重新评审' : '分析修订影响'}</button>}>
                {canUseReviewReasons ? <button type="button" disabled={busy || staleRevision || collectedReason.length > 8000}
                  onClick={() => submitRevision(true)}>可选 · 分析修订影响</button>
                  : <span className="revision-mode"><span aria-hidden="true">↶</span>退回修订</span>}
              </ComposerToolbar>
            </div> : paused ? <div className="composer-toolbar composer-actions">
              <button type="button" disabled={busy} onClick={() => act('resume', resume.payload)}>
                {resume.label}
              </button>
              <button type="button" disabled={busy} onClick={cancelDiscussion}>取消讨论</button>
            </div> : <AgentComposer key={session.id} composer={composer} text={text} setText={setText} mode={interactionMode}
              setMode={changeInteractionMode}
              roles={allowedRoles} selectedRole={!changingRequirements && interactionMode !== 'team_delegation' ? selectedRole : undefined}
              selectRole={chooseMention} clearRole={() => changeInteractionMode(resolveComposerMode(interactionMode), '')}
              reply={referencedMessage} clearReply={() => {
                setReply(null);
              }} locate={locate}
              canSend={sendAllowed && !staleContext} busy={busy} analyzingChange={changingRequirements && !!impactDraft}
              describedBy={changingRequirements ? 'composer-change-impact' : undefined}
              modeOptions={changingRequirements && !impactDraft && <ComposerMenu label="需求变更范围" disabled={busy}
                trigger={<>{changeScope === 'local' ? '局部修改' : '全局变更'}<ComposerIcon kind="chevron" /></>}
                commands={[
                  { id: 'global', label: '全局变更', selected: changeScope === 'global', run: () => setChangeScope('global') },
                  { id: 'local', label: '局部修改', selected: changeScope === 'local', run: () => setChangeScope('local') },
                ]} />}
              helper={optionalRole && reply == null ? '请先从 ＋ 引用需要复核的原发言。'
                : needsRole && !selectedRole ? '请通过 @ 选择专家。'
                : !agentsEnabled && text.trim() && !changingRequirements ? '启用自动 Agent 后可发送。'
                : interactionMode === 'question' && !availableQuestion && text.trim() ? '当前可通过 @ 指定专家排队执行。' : undefined}
              fields={<>
                {staleContext && <div className="composer-scope" role="status">关联的消息或草稿版本已失效。
                  <button type="button" disabled={busy} onClick={() => {
                    setDirectedContext(emptyContext);
                    if (staleReply) setReply(null);
                    contextTrigger.current?.click();
                  }}>重新选择上下文</button></div>}
                {compares && <details className="composer-options" open={!hasComparisonScorecard || undefined}>
                  <summary>{comparison.options.length ? `比较方案（${comparison.options.length}）` : '候选方案'}</summary>
                  <textarea aria-label="待比较方案" rows={2} maxLength={3208}
                    placeholder="每行一个方案，填写 2–8 个不同方案，每项最多 400 字。"
                    value={optionText} onChange={event => setOptionText(event.target.value)} />
                  <small>{hasComparisonScorecard && !comparison.options.length ? '将使用当前议题的评分卡选项。' : '专项比较供讨论参考。'} 正式评分卡由主讨论流程维护。</small>
                  {!comparison.valid && comparison.options.length > 0 && <p role="status">请检查候选方案的数量和长度。</p>}
                </details>}
                {showProgress && <p className="composer-scope" role="status">
                  {statusLabels[session.status]} · {nextStep} · {session.initial_draft ? '已有工作草稿' : '暂无当前工作草稿'}
                </p>}
              </>}
              chips={selectedContext.length ? <div className="context-chips">
                {selectedContext.slice(0, 2).map(renderContextChip)}
                {selectedContext.length > 2 && <details className="composer-more-context">
                  <summary>另有 {selectedContext.length - 2} 项</summary>
                  {selectedContext.slice(2).map(renderContextChip)}
                </details>}
              </div> : undefined}
              controls={!changingRequirements && <ComposerMenu label="添加上下文" searchable categorized triggerRef={contextTrigger}
                disabled={busy} trigger={<ComposerIcon kind="plus" />} commands={[...contextChoices, ...messages.filter(message =>
                  (message.input_version === undefined || message.input_version === session.input_version) && !supersededAnswers.has(message.seq))
                  .slice().reverse().map(message => ({
                    id: `msg-${message.seq}`, group: '讨论消息',
                    label: `#${message.seq} ${message.plain_summary || message.text}`,
                    selected: reply === message.seq,
                    run: () => {
                      setReply(reply === message.seq ? null : message.seq);
                      if (message.topic_id && message.topic_id !== directedContext.topic)
                        setDirectedContext(context => ({ ...context, topic: '', issue: '' }));
                      if (optionalRole && analysisRole === message.role) setAnalysisRole('');
                      composer.current?.focus({ preventScroll: true });
                    },
                  }))]} />} />}
          </form>
          {revision && !paused && <p className="composer-change-impact revision-impact" id="revision-impact" role="status">
            {staleRevision ? '目标规格或会话状态已变更。请保留需要的意见，退出后重新选择候选规格。' : canUseReviewReasons
              ? '留空将按本版评审意见修订。提交后直接启动修订和复核，通过后由你签收。'
              : '写明修改对象和预期结果。局部修改先生成预览，涉及关联风险时先确认范围。'}
          </p>}
          {changingRequirements && !paused && !revision && <details className="composer-change-impact">
            <summary id="composer-change-impact"><SidebarIcon kind="alert" />{impactDraft ? '先预览，确认后应用' : '提交将更新需求版本'}</summary>
            <p>{impactDraft ? '写明需求编号和修改内容。涉及关联风险、跨模块或全局调整时，会先请你确认范围。'
              : '当前没有草稿基线，提交会重建讨论快照。'}</p>
          </details>}
        </footer>}
      </main>
      <DiscussionSpecInspector onHistory={setReadingHistory} key={id} resize={inspectorSize.handle('调整规格检查器宽度')} gapStatus={gapStatus} collapsed={specCollapsed} onCollapse={collapseSpec} session={session} handoff={handoff} locate={locate} itemRef={itemRef} busy={busy}
        engineering={engineering} confirmLabel={gate.label} checkRevision={engineeringCheck} checkingGaps={checkingGaps || inspecting}
        onGapCheck={() => setEngineeringCheck(value => value + 1)}
        confirm={confirmSpec}
        messages={messages} roleLabels={roleLabels} historyErrorMessage={readError}
        askItem={agentsEnabled && !paused && !terminal && !revisionTarget && !busy && allowedRoles.length ? askAboutRequirement : undefined}
        discussModule={agentsEnabled && !paused && !terminal && !revisionTarget && activeDraft?.based_on_working_draft_id === activeWork?.draft_id
          ? item => discussModule(item, true) : undefined}
        editModule={!paused && !terminal && !revisionTarget ? editModule : undefined}
        workingDraft={session?.initial_draft} showConsensus={() => showReference(null)} preserveReading={preserveReading}
        workingView={showWorking && session && <WorkingDraftCard key={session.id + ':preview'} sessionId={session.id}
          draft={session.initial_draft} hasHistory={session.has_working_draft_history} checkpoint={session.working_draft_checkpoint} inputVersion={session.input_version}
          status={workingDraftStatus(session)} locate={seq => { setSpecVisibility(true); requestAnimationFrame(() => locate(seq)); }}
          itemRef={workingRef} inPanel busy={busy}
          discussModule={agentsEnabled && !paused && !terminal && !revisionTarget ? item => discussModule(item, false) : undefined}
          editModule={!paused && !terminal && !revisionTarget ? editModule : undefined} />}
        collectRevision={canRevise || canReopen ? collectRevision : undefined} revisionLength={revisionText.length}
        requestChanges={canRevise || canReopen ? openRevision : undefined} />
    </WorkspaceContent>
    {session && taskSelection && <dialog className="task-dialog role-detail" ref={taskDialog} aria-labelledby="task-dialog-title"
      onClose={() => {
        setTaskSelection(null);
        if (document.activeElement === document.body) {
          document.querySelector<HTMLButtonElement>('.sidebar-mobile-trigger')?.focus({ preventScroll: true });
        }
      }}>
      <header className="task-dialog-header">
        <span className="role-detail-icon"><SidebarIcon kind="team" /></span>
        <div><h2 id="task-dialog-title">{directedRoles.find(role => role.role === taskSelection.role)?.name ?? roleLabels[taskSelection.role] ?? taskSelection.role}</h2>
          <p>{directedRoles.find(role => role.role === taskSelection.role)?.description ?? roleDuties[taskSelection.role]}</p></div>
        <button type="button" autoFocus className="quiet-control" aria-label="关闭角色详情" title="关闭角色详情"
          onClick={() => taskDialog.current?.close()}><SidebarIcon kind="close" /></button>
      </header>
      <dl className="task-metadata">
        {selectedPerson && <div><dt>角色状态</dt><dd>{teamStatuses[selectedPerson.status]?.label ?? participantLabels[selectedPerson.status] ?? selectedPerson.status}</dd></div>}
        {(selectedTask || selectedDirected) && <div><dt>{selectedTask || selectedDirectedIsActive ? '当前任务' : '最近专项'}</dt><dd>{selectedTask
          ? taskLabels[selectedTask.kind] ?? selectedTask.kind : directedLabels[selectedDirected!.interaction_type]}</dd></div>}
        {selectedPerson?.attempt_no != null && <div><dt>执行尝试</dt><dd>第 {selectedPerson.attempt_no} 次</dd></div>}
        {roleUsage?.role === taskSelection.role && roleUsage.sessionId === session.id &&
          <div><dt>已统计 Token</dt><dd>{roleUsage.tokens.toLocaleString('zh-CN')} · 本会话 {roleUsage.observed}/{roleUsage.calls} 次模型调用有记录</dd></div>}
        {selectedPerson?.error_code && <div><dt>失败原因</dt><dd>{discussionBudgetError(selectedPerson.error_code) ?? (selectedPerson.diagnostic
          ? describeAgentDiagnostic(taskSelection.role, selectedPerson.diagnostic) : roleFailureLabels[selectedPerson.error_code] ?? selectedPerson.error_code)}</dd></div>}
      </dl>
      {directedRoles.some(role => role.role === taskSelection.role) && !terminal && !paused && <button type="button" className="role-detail-ask"
        disabled={busy} onClick={() => {
          setAnalysisRole(taskSelection.role);
          setInteractionMode('ask_agent');
          setReply(null);
          setDirectedContext(emptyContext);
          setRevision(null);
          taskDialog.current?.close();
          requestAnimationFrame(() => composer.current?.focus({ preventScroll: true }));
        }}><SidebarIcon kind="chat" />向此 Agent 提问</button>}
      <h3>{selectedTask || selectedDirected ? '任务消息' : '近期消息'}</h3>
      {relatedMessages.length > 0 ? <ul className="task-message-list">{relatedMessages.map(message => <li key={message.seq}>
        <button type="button" onClick={() => { taskDialog.current?.close(); requestAnimationFrame(() => locate(message.seq)); }}>
          <span>#{message.seq}</span><span>{message.plain_summary || message.text}</span>
        </button>
      </li>)}</ul> : <p className="task-detail-note">暂无消息。</p>}
      {selectedTask && <details className="role-detail-technical"><summary>任务技术信息</summary>
        <dl className="task-metadata">
          <div><dt>任务 ID</dt><dd><code>{selectedTask.task_id}</code></dd></div>
          <div><dt>输入版本</dt><dd>v{selectedTask.input_version}</dd></div>
          <div><dt>讨论轮次</dt><dd>第 {selectedTask.round_no} 轮</dd></div>
          <div><dt>议题</dt><dd>{selectedTask.topic_id}</dd></div>
          {!!selectedTask.issue_ids?.length && <div><dt>关联问题</dt><dd>{selectedTask.issue_ids.join('、')}</dd></div>}
        </dl>
      </details>}
    </dialog>}
    {session && selectedIssue && <IssueReferenceDialog key={`${session.id}:${selectedIssue}`} sessionId={session.id}
      issueId={selectedIssue} related={[...new Set(messages.filter((message) => message.issue_ids?.includes(selectedIssue))
        .flatMap((message) => [message.seq, ...message.source_seqs]))]}
      locate={locate} label={sourceLabel} onClose={() => setSelectedIssue(null)} />}
  </IssueLinkContext.Provider>;
}
