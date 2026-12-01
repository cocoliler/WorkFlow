import { unified } from 'unified';
import remarkParse from 'remark-parse';
import remarkGfm from 'remark-gfm';

const parser = unified().use(remarkParse).use(remarkGfm);

export function messagePreview(text: string, minimumLength = 500): string {
  if (text.length <= minimumLength) return text;
  const blocks = parser.parse(text).children;
  // Slice the original source only at a complete top-level Markdown block.
  const first = blocks.findIndex(block => block.type !== 'heading' && block.type !== 'definition');
  if (first === -1 || blocks.slice(first + 1).every(block => block.type === 'definition')) return text;
  const boundary = blocks[first].position?.end.offset;
  if (boundary === undefined) return text;
  const definitions = blocks.slice(first + 1).filter(block => block.type === 'definition')
    .map(block => text.slice(block.position!.start.offset, block.position!.end.offset));
  return [text.slice(0, boundary), ...definitions].join('\n\n');
}
