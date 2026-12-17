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

// Keep answers anchored to the current question. A generic "continue" is not a choice.
export function clarificationOptions(question: string, supplied: readonly string[] = []) {
  const choices = supplied.map(value => value.trim()).filter(value => value &&
    !/^(?:沿用讨论中已确认的信息|先采用最小可行假设|仍需确认，先暂停)/.test(value));
  if (choices.length) return [...new Set(choices)].slice(0, 4);
  if (/刷新/.test(question) && /计数/.test(question) && /保留/.test(question)
      && /归零|回到\s*0|重置为\s*0/.test(question) && !/不保留|不归零|不能|禁止/.test(question)) {
    return ['刷新后计数回到 0', '刷新后保留刷新前的计数'];
  }
  return [];
}
