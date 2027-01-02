import { useEffect, useRef } from "react";
import type { ReactNode } from "react";
import { Hexagon, X } from "lucide-react";
import { label, safeLink } from "./api";

export function Status({ value }: { value: unknown }) {
  const status = String(value || "pending");
  return <span className={`as-status as-status-${status}`}><i />{label(status)}</span>;
}

export function Empty({ title, children, icon }: { title: string; children?: ReactNode; icon?: ReactNode }) {
  return <div className="as-empty"><span className="as-empty-icon">{icon || <Hexagon size={26} strokeWidth={1.3} />}</span><strong>{title}</strong>{children && <p>{children}</p>}</div>;
}

export function Modal({ title, children, close, wide = false }: { title: string; children: ReactNode; close: () => void; wide?: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const closeRef = useRef(close); closeRef.current = close;
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    ref.current?.querySelector<HTMLElement>("input, textarea, select, button")?.focus();
    const key = (event: KeyboardEvent) => {
      if (event.key === "Escape") closeRef.current();
      if (event.key === "Tab") {
        const nodes = [...(ref.current?.querySelectorAll<HTMLElement>('button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), a[href], [tabindex="0"]') || [])];
        const first = nodes[0], last = nodes[nodes.length - 1];
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
        if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
      }
    };
    document.addEventListener("keydown", key);
    return () => { document.removeEventListener("keydown", key); previous?.focus(); };
  }, []);
  return <div className="as-overlay" onMouseDown={event => { if (event.target === event.currentTarget) close(); }}><div ref={ref} className={`as-modal${wide ? " as-modal-wide" : ""}`} role="dialog" aria-modal="true" aria-label={title}><header><h2>{title}</h2><button className="as-icon" onClick={close} aria-label="关闭"><X size={19} /></button></header>{children}</div></div>;
}

// Content stays text by default. Code and server-provided source links never inject HTML.
export function Content({ text }: { text: string }) {
  const sections = text.split(/```([^\n]*)\n([\s\S]*?)```/g);
  return <div className="as-prose">{sections.map((section, index) => {
    if (index % 3 === 1) return null;
    if (index % 3 === 2) return <pre key={index}><small>{sections[index - 1] || "代码"}</small><code>{section}</code></pre>;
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
