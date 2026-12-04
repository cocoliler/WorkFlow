import type { ReactNode } from 'react';

export type RunViewKey = 'overview' | 'workflow' | 'agents' | 'analysis' | 'replay' | 'postmortem' | 'history';

function RunSection({ title, children }: { title: string; children: ReactNode }) {
  return <section className="observation-run-section"><h2>{title}</h2>{children}</section>;
}

function CanvasSlot({ children }: { children: ReactNode }) {
  return <div className="observation-canvas-slot">{children}</div>;
}

export function RunView({ view, title, openEvents }: { view: RunViewKey; title: string; openEvents: () => void }) {
  return <main className="observation-run observation-empty">
    <header className="observation-view-header"><h1>{title}</h1><span>执行观测待接入</span></header>
    <div className="observation-run-body">
      {view === 'overview' && <>
        <section className="observation-run-summary" aria-label="运行摘要">
          <h2>暂无执行 Run</h2><p>规格和计划版本将在运行绑定后显示。</p>
          <dl>{['完成任务', '运行耗时', '执行中', '待审批'].map(metric => <div key={metric}>
            <dt>{metric}</dt><dd><span aria-hidden="true">—</span><span className="observation-sr-only">暂无数据</span></dd>
          </div>)}</dl>
        </section>
        <RunSection title="任务状态分布"><p>等待执行任务状态。</p></RunSection>
        <RunSection title="需要关注"><p>待审批、阻塞和失败事项会在这里集中显示。</p></RunSection>
        <RunSection title="活动"><button type="button" onClick={openEvents}>查看项目事件</button></RunSection>
      </>}
      {view === 'workflow' && <RunSection title="冻结计划工作流">
        <CanvasSlot><p>等待已绑定冻结计划的实际 Run。</p></CanvasSlot>
      </RunSection>}
      {view === 'agents' && <RunSection title="Agent 工作状态"><p>暂无已记录的执行实例。</p></RunSection>}
      {view === 'analysis' && <>
        <RunSection title="任务耗时分布"><p>尚未采集执行耗时。</p></RunSection>
        <RunSection title="Token 使用构成"><p>尚未采集输入和输出 Token。</p></RunSection>
        <RunSection title="工具与审批"><p>尚未采集工具调用、重试和审批等待数据。</p></RunSection>
      </>}
      {view === 'replay' && <RunSection title="历史快照">
        <CanvasSlot><p>等待带有连续执行事件序号的历史 Run。</p></CanvasSlot>
      </RunSection>}
      {view === 'postmortem' && <>
        <RunSection title="执行事实"><p>暂无可核对的运行报告及测试、产物证据。</p></RunSection>
        <RunSection title="改进建议"><p>等待事实和证据后再生成建议。</p></RunSection>
      </>}
      {view === 'history' && <RunSection title="项目运行记录"><p>暂无可读取的执行 Run。</p></RunSection>}
    </div>
  </main>;
}
