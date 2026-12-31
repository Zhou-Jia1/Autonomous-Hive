import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { Hexagon, X } from "lucide-react";
import { statuses } from "../config";

export function Badge({ value, reason }: { value: string; reason?: string }) {
  const reasons: Record<string, string> = {
    capability: "Waiting for a capability",
    permission: "Awaiting access",
    user_input: "Awaiting input",
    external_write: "Check outcome",
    dependency: "Waiting for blocked tasks",
    execution_budget: "Budget exhausted",
    provider: "Connection needs attention",
    execution_error: "Action required",
  };
  return (
    <span className={`badge status-${value}`}>
      <span />
      {(value === "cancelled" && reason === "replanned" && "Superseded") ||
        (value === "blocked" && reason && reasons[reason]) ||
        statuses[value] ||
        value}
    </span>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return (
    <div className="empty">
      <Hexagon size={36} strokeWidth={1} />
      <p>{children}</p>
    </div>
  );
}

export function Modal({
  title,
  close,
  children,
  busy = false,
}: {
  title: string;
  close: () => void;
  children: ReactNode;
  busy?: boolean;
}) {
  const dialog = useRef<HTMLElement>(null);
  const closeRef = useRef(close);
  const busyRef = useRef(busy);
  closeRef.current = close;
  busyRef.current = busy;
  const [previousFocus] = useState(
    () => document.activeElement as HTMLElement | null,
  );
  useEffect(() => {
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const element = dialog.current!;
    (
      element.querySelector<HTMLElement>("input, textarea, select, button") ||
      element
    ).focus();
    function keydown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        event.preventDefault();
        if (!busyRef.current) closeRef.current();
      }
      if (event.key !== "Tab") return;
      const targets = Array.from(
        element.querySelectorAll<HTMLElement>(
          'button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), a[href], [tabindex="0"]',
        ),
      );
      const first = targets[0],
        last = targets[targets.length - 1];
      if (!first) {
        event.preventDefault();
        element.focus();
      } else if (
        event.shiftKey &&
        (document.activeElement === first || document.activeElement === element)
      ) {
        event.preventDefault();
        last.focus();
      } else if (
        !event.shiftKey &&
        (document.activeElement === last || document.activeElement === element)
      ) {
        event.preventDefault();
        first.focus();
      }
    }
    document.addEventListener("keydown", keydown);
    return () => {
      document.body.style.overflow = previousOverflow;
      document.removeEventListener("keydown", keydown);
      if (previousFocus?.isConnected) previousFocus.focus();
    };
  }, [previousFocus]);
  return (
    <div
      className="modal-backdrop"
      onClick={(event) => {
        if (event.target === event.currentTarget && !busy) close();
      }}
    >
      <section
        className="modal"
        ref={dialog}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        tabIndex={-1}
      >
        <div className="section-heading">
          <h2>{title}</h2>
          <button
            className="icon-button"
            onClick={close}
            aria-label="Close dialog"
            disabled={busy}
          >
            <X />
          </button>
        </div>
        {children}
      </section>
    </div>
  );
}
