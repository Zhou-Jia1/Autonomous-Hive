export function safeLink(value: unknown): string | undefined {
  if (typeof value !== "string" || !value) return;
  try {
    const url = new URL(value, location.origin);
    if (["https:", "http:"].includes(url.protocol) && (url.origin === location.origin || url.protocol === "https:")) return url.href;
  } catch { /* Invalid links are displayed as text. */ }
}

// Content stays text by default. Code and server-provided source links never inject HTML.
export function Content({ text }: { text: string }) {
  const sections = text.split(/```([^\n]*)\n([\s\S]*?)```/g);
  return <div className="as-prose">{sections.map((section, index) => {
    if (index % 3 === 1) return null;
    if (index % 3 === 2) return <pre key={index}><small>{sections[index - 1] || "Code"}</small><code>{section}</code></pre>;
    return section.split("\n").map((line, lineIndex) => {
      const content = line.split(/(\[[^\]]+\]\(https?:\/\/[^\s)]+\))/g).map((part, partIndex) => {
        const match = part.match(/^\[([^\]]+)\]\(([^)]+)\)$/);
        const href = match && safeLink(match[2]);
        return href ? <a key={partIndex} href={href} target="_blank" rel="noreferrer">{match![1]}</a> : part;
      });
      if (line.startsWith("### ")) return <h4 key={`${index}-${lineIndex}`}>{line.slice(4)}</h4>;
      if (line.startsWith("## ")) return <h3 key={`${index}-${lineIndex}`}>{line.slice(3)}</h3>;
      if (line.startsWith("# ")) return <h3 key={`${index}-${lineIndex}`}>{line.slice(2)}</h3>;
      return <p key={`${index}-${lineIndex}`}>{content.length === 1 && !line ? <br /> : content}</p>;
    });
  })}</div>;
}
