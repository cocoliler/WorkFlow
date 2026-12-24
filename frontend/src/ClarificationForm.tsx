import { useId, useRef, useState } from 'react';
import { formatInlineText } from './DiscussionMessageText';
import { reviewOption, reviewQuestion, reviewSummary } from './designReview';
import type { ClarificationAnswer, InitialQuestionDetail } from './discussions';

import { clarificationOptions } from './clarificationReading';

type Answer = { choice: string | null; custom: string };

export function ClarificationForm({ questions, options, details, busy, error, initialAnswers, hidden, compact, onCancel, onSubmit }: {
  questions: string[];
  options?: Record<string, string[]>;
  details?: Record<string, InitialQuestionDetail>;
  busy: boolean;
  error: string;
  initialAnswers?: ClarificationAnswer[];
  hidden?: boolean;
  compact?: boolean;
  onCancel?: () => void;
  onSubmit: (text: string, answers: ClarificationAnswer[]) => void;
}) {
  const customFields = useRef<Array<HTMLTextAreaElement | null>>([]);
  const titleId = useId();
  const prompts = questions.length ? questions : ['你想补充什么？'];
  const suggestions = prompts.map(question =>
    clarificationOptions(question, options && Object.hasOwn(options, question) ? options[question] : []));
  const [answers, setAnswers] = useState<Answer[]>(() => prompts.map((_, index) => {
    const answer = initialAnswers?.[index]?.answer;
    if (!answer) return { choice: suggestions[index].length ? null : '', custom: '' };
    return suggestions[index].includes(answer) ? { choice: answer, custom: '' } : { choice: '', custom: answer };
  }));
  const values = answers.map((answer) => answer.choice === '' ? answer.custom.trim() : answer.choice ?? '');
  const complete = values.every(Boolean);
  const text = questions.length
    ? questions.map((prompt, index) => `${index + 1}. ${prompt}\n回答：${values[index]}`).join('\n\n')
    : values[0];
  const tooLong = Array.from(text).length > 8000;

  function updateAnswer(questionIndex: number, update: Partial<Answer>) {
    setAnswers((previous) => previous.map((answer, index) => index === questionIndex ? { ...answer, ...update } : answer));
  }

  return <section className={compact ? 'clarification-card review-clarification' : 'clarification-card'}
    id={onCancel ? 'clarification-edit' : undefined} hidden={hidden} aria-labelledby={titleId}>
    {compact ? <span id={titleId} hidden>评审确认</span>
      : <h2 id={titleId} tabIndex={onCancel ? -1 : undefined}>{onCancel ? '重新回答' : '补充信息'}</h2>}
    {onCancel && <p className="clarification-edit-note">提交后，Agent 会按修改后的答案重新展开讨论。</p>}
    <form className="live-form clarification-form" onSubmit={(event) => {
      event.preventDefault();
      if (complete && !tooLong && !busy) onSubmit(text, prompts.map((question, index) => ({
        question, answer: values[index], options: suggestions[index],
      })));
    }}>
      <div className="clarification-questions">
        {prompts.map((question, index) => {
          const current = answers[index];
          const group = `${titleId}-answer-${index}`;
          const presentation = compact ? reviewQuestion(question) : undefined;
          const reason = details?.[question]?.reason;
          const context = presentation?.context || (reason ? reviewSummary(reason) : '');
          const optionLabels = compact ? suggestions[index].map(reviewOption) : suggestions[index];
          const hasOriginal = compact && (question !== (presentation?.prompt || presentation?.title)
            || !!reason || optionLabels.some((label, i) => label !== suggestions[index][i]));
          return <fieldset className="clarification-options" key={index} disabled={busy}>
            <legend>{compact ? presentation?.title || presentation?.prompt
              : <>{prompts.length > 1 && `${index + 1}. `}{formatInlineText(question)}</>}</legend>
            {presentation?.title && presentation.prompt && <p className="review-question">{presentation.prompt}</p>}
            {compact && context && <p className="review-context">{context}</p>}
            {!compact && details?.[question] && <p>{details[question].reason}
              {!!details[question].affected_modules.length && `（影响 ${details[question].affected_modules.join('、')}）`}
            </p>}
            {suggestions[index].map((suggestion, optionIndex) => <label className="clarification-option" key={suggestion}>
              <input type="radio" name={group} checked={current.choice === suggestion}
                onChange={() => updateAnswer(index, { choice: suggestion })} />
              <span>{optionLabels[optionIndex] || `选项 ${optionIndex + 1}（见原文）`}</span>
            </label>)}
            <label className="clarification-option">
              <input type="radio" name={group} checked={current.choice === ''} onChange={() => {
                updateAnswer(index, { choice: '' });
                requestAnimationFrame(() => customFields.current[index]?.focus());
              }} />
              <span>自由填写</span>
            </label>
            {current.choice === '' && <textarea ref={(element) => { customFields.current[index] = element; }} rows={2}
              aria-label={`第 ${index + 1} 题的自由回答`} placeholder="输入你的回答" value={current.custom}
              onChange={(event) => updateAnswer(index, { custom: event.target.value })} />}
            {presentation?.impact && <p className="review-context">{presentation.impact}</p>}
            {hasOriginal && <details className="review-original">
              <summary>查看问题原文</summary>
              <p>{question}</p>
              {reason && <p>{reason}</p>}
              {!!details?.[question]?.affected_modules.length && <p>关联模块 {details[question].affected_modules.join('、')}</p>}
              {optionLabels.some((label, i) => label !== suggestions[index][i]) && <ol>
                {suggestions[index].map(option => <li key={option}>{option}</li>)}
              </ol>}
            </details>}
          </fieldset>;
        })}
      </div>
      {(tooLong || error) && <p className="clarification-error" role="alert">{tooLong ? '总长度超过 8,000 字，请缩短回答。' : error}</p>}
      <div className="action-row clarification-actions">
        {onCancel && <button type="button" disabled={busy} onClick={onCancel}>取消修改</button>}
        <button className="primary" disabled={busy || !complete || tooLong}>
          {busy ? '提交中…' : onCancel ? '重新提交' : compact ? '确认并继续' : '提交并继续'}
        </button>
      </div>
    </form>
  </section>;
}
