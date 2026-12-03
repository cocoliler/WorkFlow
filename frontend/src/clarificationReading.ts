import type { ClarificationAnswer } from './discussions';

// Historical submissions serialized this exact numbered form before the API stored answer records.
export function legacyClarificationAnswers(text: string): ClarificationAnswer[] {
  const parts = text.split(/\r?\n\r?\n(?=\d+\. )/);
  const parsed = parts.map((part, index) => new RegExp(`^${index + 1}\\. (.+?)\\r?\\n回答：([\\s\\S]+)$`).exec(part));
  if (!parsed.every(part => part?.[1].trim() && part[2].trim())) return [];
  return parsed.map(part => ({ question: part![1], answer: part![2], options: [] }));
}

export function groupedClarificationAnswers(answers: ClarificationAnswer[]) {
  const groups = new Map<string, number[]>();
  for (const [index, { answer }] of answers.entries()) {
    const numbers = groups.get(answer);
    if (numbers) numbers.push(index + 1);
    else groups.set(answer, [index + 1]);
  }
  return [...groups].map(([answer, numbers]) => ({ answer, numbers }));
}

export function legacyClarificationQuestions(text: string) {
  const questions = text.replace(/^需要用户补充关键事实：/, '').split('；').map(value => value.trim());
  return questions.length > 1 && questions.every(value => /[？?]/.test(value)) ? questions : [];
}
