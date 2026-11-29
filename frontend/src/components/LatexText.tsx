"use client";

import katex from "katex";
import "katex/dist/katex.min.css";

/** 行内公式渲染：$...$ 与 $$...$$ 交给 KaTeX，其余纯文本。 */
export function LatexText({ text }: { text: string }) {
  if (!text) return null;
  const parts = text.split(/(\$\$[^$]+\$\$|\$[^$]+\$)/g);
  return (
    <>
      {parts.map((p, i) => {
        if (p.startsWith("$$") && p.endsWith("$$")) {
          return (
            <span
              key={i}
              aria-label="公式"
              dangerouslySetInnerHTML={{
                __html: katex.renderToString(p.slice(2, -2), {
                  displayMode: true,
                  throwOnError: false,
                }),
              }}
            />
          );
        }
        if (p.startsWith("$") && p.endsWith("$") && p.length > 2) {
          return (
            <span
              key={i}
              dangerouslySetInnerHTML={{
                __html: katex.renderToString(p.slice(1, -1), {
                  throwOnError: false,
                }),
              }}
            />
          );
        }
        return <span key={i}>{p}</span>;
      })}
    </>
  );
}
