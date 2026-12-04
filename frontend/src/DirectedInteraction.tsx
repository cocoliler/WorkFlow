import { useId, useRef, useState } from 'react';
import type { KeyboardEvent } from 'react';
import type { Action, DirectedTask, DirectedType, Message } from './discussions';

const statusLabels: Record<DirectedTask['execution_status'], string> = {
  QUEUED: '专项已排队', RUNNING: '专项执行中', COMPLETED: '已完成', FAILED: '执行失败',
  CANCELED: '已取消', CANCELING: '正在取消', STALE: '已失效',
};
const statusMarks: Record<DirectedTask['execution_status'], string> = {
  QUEUED: '◷', RUNNING: '◔', COMPLETED: '✓', FAILED: '!', CANCELED: '–', CANCELING: '◷', STALE: '–',
};
const failureHints: Record<string, string> = {
  timeout: '模型响应超时', rate_limit: '模型服务调用受限', invalid_output: '结果未通过校验',
  PROVIDER_CONFIG: '模型配置不可用', PROCESS_INTERRUPTED: '服务中断',
};

export function DirectedMessageActions({ message, busy, specialists, canAddressAuthor, onSources, begin }: {
  message: Message; busy: boolean; specialists: boolean; canAddressAuthor: boolean; onSources?: () => void;
  begin: (kind: DirectedType | 'question', message: Message) => void;
}) {
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [copyStatus, setCopyStatus] = useState('');
  const followUp = canAddressAuthor ? '追问' : '回复';
  const apply = (kind: DirectedType | 'question') => begin(kind, message);

  function toggleMenu() {
    const panel = menu.current;
    const anchor = trigger.current;
    if (!panel || !anchor) return;
    if (panel.matches(':popover-open')) {
      panel.hidePopover();
      return;
    }
    panel.showPopover();
    const box = anchor.getBoundingClientRect();
    const top = box.bottom + panel.offsetHeight + 6 <= window.innerHeight ? box.bottom + 5 : box.top - panel.offsetHeight - 5;
    panel.style.left = `${Math.max(8, Math.min(box.right - panel.offsetWidth, window.innerWidth - panel.offsetWidth - 8))}px`;
    panel.style.top = `${Math.max(8, top)}px`;
    menuButtons()[0]?.focus();
  }

  function menuButtons() {
    return [...(menu.current?.querySelectorAll<HTMLButtonElement>('button:not(:disabled)') ?? [])]
      .filter((button) => button.getClientRects().length > 0);
  }

  function onMenuKey(event: KeyboardEvent<HTMLDivElement>) {
    const buttons = menuButtons();
    if (!buttons.length) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      menu.current?.hidePopover();
      trigger.current?.focus();
      return;
    }
    const index = buttons.findIndex((button) => button === document.activeElement);
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1
      : event.key === 'ArrowDown' ? (index + 1) % buttons.length
      : event.key === 'ArrowUp' ? (index - 1 + buttons.length) % buttons.length : null;
    if (next !== null) {
      event.preventDefault();
      buttons[next]?.focus();
    }
  }

  function closeAnd(action: () => void) {
    menu.current?.hidePopover();
    action();
  }

  async function copyMessage() {
    try {
      await navigator.clipboard.writeText(message.text);
      setCopyStatus('已复制内容');
    } catch {
      setCopyStatus('无法访问剪贴板，可选中文字后复制');
    }
  }

  return <div className="message-actions" role="group" aria-label={`消息 #${message.seq} 操作`}>
    <button className="quiet-control message-primary-action" type="button" disabled={busy} aria-label={followUp} title={followUp}
      onClick={() => apply(followUp === '追问' ? 'ask_agent' : 'question')}><span aria-hidden="true">↩</span></button>
    {specialists && <button className="quiet-control message-primary-action" type="button" disabled={busy}
      title="深入分析" aria-label="深入分析" onClick={() => apply('focused_analysis')}><span aria-hidden="true">⊕</span></button>}
    <button ref={trigger} className="quiet-control message-more" type="button" aria-label="更多操作" title="更多操作"
      aria-expanded={open} aria-controls={id} aria-haspopup="menu" onClick={toggleMenu}><span aria-hidden="true">⋯</span></button>
    <div className="message-action-menu" id={id} ref={menu} popover="auto" role="menu" aria-label="更多消息操作"
      onToggle={(event) => setOpen(event.currentTarget.matches(':popover-open'))} onKeyDown={onMenuKey}
      onBlur={(event) => {
        if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget) && event.relatedTarget !== trigger.current
            && event.currentTarget.matches(':popover-open')) event.currentTarget.hidePopover();
      }}>
      <button className="touch-message-action" type="button" role="menuitem" disabled={busy} onClick={() =>
        closeAnd(() => apply(followUp === '追问' ? 'ask_agent' : 'question'))}>{followUp}</button>
      {specialists && <>
        <button className="touch-message-action" type="button" role="menuitem" disabled={busy}
          onClick={() => closeAnd(() => apply('focused_analysis'))}>深入分析</button>
        <button type="button" role="menuitem" disabled={busy} onClick={() => closeAnd(() => apply('compare_options'))}>比较其他方案</button>
        <button type="button" role="menuitem" disabled={busy} onClick={() => closeAnd(() => apply('request_second_opinion'))}>请求其他专家</button>
        <button type="button" role="menuitem" disabled={busy} onClick={() => closeAnd(() => apply('team_delegation'))}>交给主持人分派</button>
      </>}
      <button type="button" role="menuitem" disabled={busy} onClick={() => closeAnd(() => apply('question'))}>引用当前消息</button>
      <button type="button" role="menuitem" disabled={!onSources} onClick={() => closeAnd(() => onSources?.())}>查看来源</button>
      <button type="button" role="menuitem" onClick={() => {
        setCopyStatus('');
        void copyMessage();
        menu.current?.hidePopover();
        trigger.current?.focus();
      }}>复制内容</button>
    </div>
    <span className="copy-feedback" role="status">{copyStatus}</span>
  </div>;
}

export function DirectedTaskState({ task, role, moduleName, message, original, busy, allowChanges, locate, followUp, act }: {
  task: DirectedTask; role: string; message: Message; original?: Message; busy: boolean; allowChanges: boolean;
  moduleName?: string;
  locate: (seq: number) => void; followUp?: () => void; act: (action: Action, payload: object) => void;
}) {
  if (task.result_message_seq === message.seq) {
    return <div className="directed-result-context">
      {moduleName && <span>{moduleName}</span>}
      <button type="button" className="quiet-control" onClick={() => locate(task.focus_seq)}>原问题 #{task.focus_seq}</button>
      {original?.reply_to_seq != null && <button type="button" className="quiet-control" onClick={() => locate(original.reply_to_seq!)}>引用 #{original.reply_to_seq}</button>}
      {task.submitted_message_seq != null ? <button type="button" className="quiet-control" onClick={() => locate(task.submitted_message_seq!)}>已提交主持人核对</button>
        : task.execution_status === 'COMPLETED' && <>
          <span>供参考</span>
          {allowChanges && <button type="button" className="quiet-control" disabled={busy || !message.source_seqs.some((seq) => seq !== task.focus_seq)}
            title="提交后由主持人核对" onClick={() => act('submit_directed_to_host', { interaction_id: task.interaction_id })}>提交给主持人</button>}
        </>}
      {task.execution_status === 'COMPLETED' && allowChanges && followUp &&
        <button type="button" className="quiet-control" disabled={busy} onClick={followUp}>继续追问</button>}
    </div>;
  }
  if (task.focus_seq !== message.seq) return null;
  const status = task.execution_status;
  return <div className="directed-task-state" data-status={status} aria-label="专项任务状态">
    <span role="status"><span className="directed-status-mark" aria-hidden="true">{statusMarks[status]}</span>{role} · {statusLabels[status]}
      {moduleName && ` · ${moduleName}`}
      {status === 'FAILED' && task.error_code && ` · ${failureHints[task.error_code] ?? '请稍后重试'}`}
      {status === 'CANCELING' && ' · 等待当前调用结束'}
    </span>
    {task.result_message_seq != null && <button type="button" className="quiet-control" onClick={() => locate(task.result_message_seq!)}>查看回答</button>}
    {allowChanges && ['QUEUED', 'RUNNING'].includes(status) && <button type="button" className="quiet-control" disabled={busy}
      onClick={() => act('cancel_directed', { interaction_id: task.interaction_id })}>取消</button>}
    {allowChanges && status === 'FAILED' && task.can_retry && <button type="button" className="quiet-control" disabled={busy}
      onClick={() => act('retry_directed', { interaction_id: task.interaction_id })}>重试</button>}
  </div>;
}
