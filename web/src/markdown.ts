import katex from "katex";
import { marked } from "marked";

marked.setOptions({
  breaks: true,
  gfm: true,
});

/**
 * Render Markdown with KaTeX support for $$display$$ and $inline$ math.
 */
export function renderMarkdownWithMath(md: string): string {
  if (!md) return "";
  const placeholders: string[] = [];

  const stash = (html: string) => {
    const idx = placeholders.length;
    placeholders.push(html);
    return `@@KATEX_PLACEHOLDER_${idx}@@`;
  };

  // Preserve fenced code blocks so $ inside code isn't parsed as math
  const codeBlocks: string[] = [];
  let text = md.replace(/```[\s\S]*?```/g, (block) => {
    const idx = codeBlocks.length;
    codeBlocks.push(block);
    return `@@CODE_BLOCK_${idx}@@`;
  });

  // Display math $$...$$
  text = text.replace(/\$\$([\s\S]+?)\$\$/g, (_m, expr) => {
    try {
      return stash(katex.renderToString(expr.trim(), { displayMode: true, throwOnError: false }));
    } catch {
      return _m;
    }
  });

  // Inline math $...$
  text = text.replace(/(?<!\$)\$(?!\s)([^$\n]+?)(?<!\s)\$(?!\$)/g, (_m, expr) => {
    try {
      return stash(katex.renderToString(expr.trim(), { displayMode: false, throwOnError: false }));
    } catch {
      return _m;
    }
  });

  // Restore fenced code blocks before marked parses
  text = text.replace(/@@CODE_BLOCK_(\d+)@@/g, (_m, idx) => codeBlocks[Number(idx)] ?? "");

  let html = marked.parse(text) as string;
  html = html.replace(/@@KATEX_PLACEHOLDER_(\d+)@@/g, (_m, idx) => placeholders[Number(idx)] ?? "");
  return html;
}
