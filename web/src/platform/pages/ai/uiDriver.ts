// Web UI test driver: runs UI steps against the real platform UI loaded in
// an isolated sandbox iframe (?sandbox=1 → fresh in-memory data, never the
// working store). Locates elements by accessible name / visible text and
// captures a sanitized DOM snapshot as step evidence.
import type { UiDriver } from "../../core/runtime.ts";

const W = 1280;
const H = 820;

function wait(ms: number) { return new Promise((r) => setTimeout(r, ms)); }

async function until<T>(fn: () => T | null | undefined | false, timeout = 6000): Promise<T | null> {
  const t0 = Date.now();
  while (Date.now() - t0 < timeout) {
    const v = fn();
    if (v) return v;
    await wait(80);
  }
  return null;
}

function snapshot(doc: Document): string {
  const clone = doc.body.cloneNode(true) as HTMLElement;
  clone.querySelectorAll("script, iframe").forEach((n) => n.remove());
  clone.querySelectorAll("input").forEach((n) => n.setAttribute("value", (n as HTMLInputElement).value));
  const html = clone.innerHTML;
  return html.length > 160_000 ? `${html.slice(0, 160_000)}<!-- 已截断 -->` : html;
}

function byText(doc: Document, text: string): HTMLElement | null {
  const candidates = [...doc.querySelectorAll<HTMLElement>("button, a, [role=tab], [role=button], [role=option], label, summary")];
  return candidates.find((el) => el.getAttribute("aria-label") === text) ?? candidates.find((el) => el.innerText.trim() === text) ?? candidates.find((el) => el.innerText.includes(text)) ?? null;
}

function fieldByLabel(doc: Document, text: string): HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement | null {
  const labelled = doc.querySelector<HTMLInputElement>(`[aria-label="${CSS.escape(text)}"]`);
  if (labelled) return labelled;
  const label = [...doc.querySelectorAll("label")].find((l) => l.innerText.replace("*", "").trim().startsWith(text));
  if (!label) return null;
  const forId = label.getAttribute("for");
  return (forId ? doc.getElementById(forId) : label.parentElement?.querySelector("input, textarea, select")) as HTMLInputElement | null;
}

function setNative(el: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement, value: string) {
  const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto, "value")!.set!.call(el, value);
  el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
}

export function iframeUiDriver(): UiDriver {
  let frame: HTMLIFrameElement | null = null;
  let user = "";
  const ensure = async (as: string) => {
    if (frame && user === as) return frame;
    frame?.remove();
    user = as;
    frame = document.createElement("iframe");
    frame.title = "UI 测试沙箱";
    frame.setAttribute("aria-hidden", "true");
    Object.assign(frame.style, { position: "fixed", left: "-10000px", top: "0", width: `${W}px`, height: `${H}px`, border: "0" });
    frame.src = `${location.pathname}?sandbox=1&as=${encodeURIComponent(as)}#/`;
    document.body.appendChild(frame);
    await new Promise((r) => frame!.addEventListener("load", r, { once: true }));
    await until(() => frame!.contentDocument?.querySelector(".shell"), 15000);
    return frame;
  };
  return async (step, as) => {
    const f = await ensure(as);
    const doc = f.contentDocument!;
    const win = f.contentWindow!;
    switch (step.op) {
      case "goto": {
        win.location.hash = step.target.replace(/^#?/, "#");
        await wait(250);
        await until(() => !doc.querySelector(".skeleton"), 8000);
        return { ok: true, detail: `打开 ${step.target}`, snapshot: snapshot(doc) };
      }
      case "click": {
        const el = await until(() => byText(doc, step.target));
        if (!el) return { ok: false, detail: `找不到可点击元素“${step.target}”`, snapshot: snapshot(doc) };
        el.click();
        await wait(300);
        return { ok: true, detail: `点击“${step.target}”`, snapshot: snapshot(doc) };
      }
      case "fill":
      case "select": {
        const el = await until(() => fieldByLabel(doc, step.target));
        if (!el) return { ok: false, detail: `找不到字段“${step.target}”`, snapshot: snapshot(doc) };
        setNative(el, step.value ?? "");
        await wait(120);
        return { ok: true, detail: `${step.target} = ${step.value}` };
      }
      case "expect_text": {
        const ok = await until(() => doc.body.innerText.includes(step.target), 8000);
        return { ok: !!ok, detail: ok ? `页面包含“${step.target}”` : `页面未出现“${step.target}”`, snapshot: snapshot(doc) };
      }
      case "expect_no_text": {
        await wait(400);
        const present = doc.body.innerText.includes(step.target);
        return { ok: !present, detail: present ? `页面不应出现“${step.target}”` : `页面未出现“${step.target}”（符合预期）`, snapshot: snapshot(doc) };
      }
    }
  };
}
