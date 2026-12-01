import { formatInlineText, MessageLink } from './DiscussionMessageText';
import { groupedClarificationAnswers } from './clarificationReading';
import type { ClarificationAnswer, Message } from './discussions';
import type { DisplayMode } from './discussionTimeline';

export function ClarificationRecord({ message, questions, answers, mode }: {
  message: Message;
  questions?: string[];
  answers?: ClarificationAnswer[];
  mode: DisplayMode;
}) {
  const detailed = mode === 'detailed';
  const groups = answers && groupedClarificationAnswers(answers);
  return <div className="clarification-record">
    {questions && <ol className="clarification-record-questions">
      {questions.map((question, index) => <li key={index}>{formatInlineText(question)}</li>)}
    </ol>}
    {groups && <ol className="clarification-replies">
      {groups.map(({ answer, numbers }) => <li key={numbers[0]}>
        <span className="reading-meta">第 {numbers.join('、')} 题{numbers.length > 1 && `共用回答（${numbers.length} 题）`}</span>
        <p>{answer}</p>
      </li>)}
    </ol>}
    {message.replaces_answer_seq != null && <div className="reading-meta">
      替换回答 <MessageLink seq={message.replaces_answer_seq} />
    </div>}
    <details className="agent-message-details" open={detailed || undefined}>
      <summary>{answers ? '查看完整问题、答案与原始记录' : '查看原始问题记录'}</summary>
      {answers && <ol className="clarification-record-questions">{answers.map(({ question, answer }, index) =>
        <li key={index}>{formatInlineText(question)}<p>{answer}</p></li>)}</ol>}
      <pre className="reading-original">{message.text}</pre>
    </details>
  </div>;
}
