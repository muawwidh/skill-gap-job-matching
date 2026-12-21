import { Info } from "lucide-react";
import { useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { createPortal } from "react-dom";

const WIDTH = 256; // w-64
const MARGIN = 8;

/**
 * Info button with a short explanation, linked with aria-describedby.
 * Rendered in document.body so animated elements cannot paint over the bubble.
 */
export function Tip({ label, children, align = "center", text }: {
  label: string; children: ReactNode; align?: "center" | "left" | "right"; text?: ReactNode;
}) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const [style, setStyle] = useState<CSSProperties>({});
  const root = useRef<HTMLSpanElement>(null);
  const bubble = useRef<HTMLSpanElement>(null);

  useEffect(() => {
    if (!open) return;
    const away = (event: MouseEvent) => {
      const target = event.target as Node;
      if (!root.current?.contains(target) && !bubble.current?.contains(target)) setOpen(false);
    };
    document.addEventListener("mousedown", away);
    return () => document.removeEventListener("mousedown", away);
  }, [open]);

  useLayoutEffect(() => {
    if (!open) return;
    const place = () => {
      const rect = root.current?.getBoundingClientRect();
      if (!rect) return;
      const width = Math.min(WIDTH, window.innerWidth - 2 * MARGIN);
      let left = align === "left" ? rect.left : align === "right" ? rect.right - width : rect.left + rect.width / 2 - width / 2;
      left = Math.max(MARGIN, Math.min(left, window.innerWidth - width - MARGIN));
      setStyle({ position: "fixed", top: rect.bottom + MARGIN, left, width });
    };
    place();
    window.addEventListener("scroll", place, true);
    window.addEventListener("resize", place);
    return () => {
      window.removeEventListener("scroll", place, true);
      window.removeEventListener("resize", place);
    };
  }, [open, align]);

  return (
    <span ref={root} className="relative inline-flex items-center" onMouseEnter={() => setOpen(true)} onMouseLeave={() => setOpen(false)}>
      <button
        aria-describedby={id}
        aria-expanded={open}
        aria-label={label}
        className="inline-flex items-center gap-1 rounded-full text-muted transition-colors hover:text-ink"
        onBlur={() => setOpen(false)}
        onClick={() => setOpen((value) => !value)}
        onFocus={() => setOpen(true)}
        onKeyDown={(event) => { if (event.key === "Escape") setOpen(false); }}
        type="button"
      >
        {text ? <span className="text-xs font-medium">{text}</span> : null}
        <Info size={14} aria-hidden="true" />
      </button>
      {createPortal(
        <span
          ref={bubble}
          className={`z-50 rounded-lg border border-line bg-white p-3 text-left text-xs font-normal normal-case leading-relaxed tracking-normal text-ink shadow-[0_10px_30px_-12px_rgba(18,22,28,0.35)] ${open ? "block" : "hidden"}`}
          id={id}
          role="tooltip"
          style={style}
        >
          {children}
        </span>,
        document.body,
      )}
    </span>
  );
}
