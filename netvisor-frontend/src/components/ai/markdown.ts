/**
 * Shared AI markdown rendering — marked + DOMPurify (tiny, no bloat).
 * Used by the chat panel, the one-click analysis panel and the
 * explain-this-packet block so every AI answer renders identically.
 */
import { marked } from "marked";
import DOMPurify from "dompurify";

/** Render markdown to sanitized HTML. */
export function renderMarkdown(md: string): string {
  const html = marked.parse(md, { async: false, breaks: true });
  return DOMPurify.sanitize(html);
}

/** Tailwind arbitrary variants styling the markdown output. */
export const MD_CLASSES =
  "[&_h1]:text-base [&_h1]:font-semibold [&_h1]:my-2 [&_h2]:text-sm [&_h2]:font-semibold [&_h2]:my-2 " +
  "[&_h3]:text-sm [&_h3]:font-medium [&_h3]:my-2 [&_p]:my-2 [&_ul]:list-disc [&_ul]:pl-5 [&_ul]:my-2 " +
  "[&_ol]:list-decimal [&_ol]:pl-5 [&_ol]:my-2 [&_li]:my-0.5 [&_strong]:font-semibold " +
  "[&_code]:bg-zinc-800 [&_code]:px-1 [&_code]:py-0.5 [&_code]:rounded [&_code]:text-[11px] [&_code]:font-mono " +
  "[&_pre]:bg-zinc-800 [&_pre]:rounded [&_pre]:p-2 [&_pre]:overflow-x-auto [&_pre]:my-2 [&_pre_code]:bg-transparent [&_pre_code]:p-0 " +
  "[&_a]:text-blue-400 [&_a]:underline [&_blockquote]:border-l-2 [&_blockquote]:border-zinc-700 " +
  "[&_blockquote]:pl-2 [&_blockquote]:text-zinc-400 [&_table]:text-xs [&_table]:my-2 " +
  "[&_th]:border [&_th]:border-zinc-700 [&_th]:px-1.5 [&_th]:py-0.5 [&_td]:border [&_td]:border-zinc-700 [&_td]:px-1.5 [&_td]:py-0.5";