import { unified } from 'unified';
import remarkParse from 'remark-parse';
import remarkGfm from 'remark-gfm';

const parser = unified().use(remarkParse).use(remarkGfm);

export function messagePreview(text: string): string {
  if (text.length <= 500) return text;
  const blocks = parser.parse(text).children;
  // Slice the original source only at a complete top-level Markdown block.
  const first = blocks.findIndex(block => block.type !== 'heading' && block.type !== 'definition');
  if (first === -1 || first === blocks.length - 1) return text;
  const boundary = blocks[first].position?.end.offset;
  return boundary === undefined ? text : text.slice(0, boundary);
}
