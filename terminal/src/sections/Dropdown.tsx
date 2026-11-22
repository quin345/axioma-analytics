import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { imgChevronDown } from "../assets";

export interface DropdownOption {
  value: string;
  label: string;
  // Muted second line, e.g. "icmarketssc · 48664595".
  secondary?: string;
  // Small muted tag after the label, e.g. "historical".
  tag?: string;
  // Right-aligned muted text, e.g. a count or a last-seen age.
  meta?: string;
  // Rendered dimmed (stale instrument).
  dim?: boolean;
  // Options with the same group are listed together under a heading.
  group?: string;
}

type Props = {
  options: DropdownOption[];
  value: string | null;
  onChange: (value: string) => void;
  // The text shown in the closed control (the caller decides Loading/Unavailable).
  display: string;
  ariaLabel: string;
  disabled?: boolean;
  // Popover width in px; never narrower than the control.
  popoverWidth?: number;
};

// A button + listbox popover. The popover is portalled to <body> with fixed
// positioning because the control bar's ancestors clip their overflow.
export default function Dropdown({
  options,
  value,
  onChange,
  display,
  ariaLabel,
  disabled,
  popoverWidth,
}: Props) {
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const [pos, setPos] = useState<{ left: number; top: number; width: number } | null>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const typed = useRef({ text: "", at: 0 });
  const listId = useId();

  const close = useCallback((refocus: boolean) => {
    setOpen(false);
    if (refocus) buttonRef.current?.focus();
  }, []);

  const openList = () => {
    const i = options.findIndex((o) => o.value === value);
    setActive(i === -1 ? 0 : i);
    const r = buttonRef.current?.getBoundingClientRect();
    if (!r) return;
    const width = Math.max(popoverWidth ?? r.width, r.width);
    const left = Math.max(8, Math.min(r.left, window.innerWidth - width - 8));
    setPos({ left, top: r.bottom + 4, width });
    setOpen(true);
  };

  const choose = (i: number) => {
    const o = options[i];
    if (o) onChange(o.value);
    close(true);
  };

  // Outside click, resize and scroll outside the list close the popover.
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      const t = e.target as Node;
      if (buttonRef.current?.contains(t) || listRef.current?.contains(t)) return;
      close(false);
    };
    const onScroll = (e: Event) => {
      if (listRef.current?.contains(e.target as Node)) return;
      close(false);
    };
    const onResize = () => close(false);
    document.addEventListener("mousedown", onDown);
    window.addEventListener("resize", onResize);
    window.addEventListener("scroll", onScroll, true);
    return () => {
      document.removeEventListener("mousedown", onDown);
      window.removeEventListener("resize", onResize);
      window.removeEventListener("scroll", onScroll, true);
    };
  }, [open, close]);

  // Take focus on open so the keys work; keep the active option in view.
  useLayoutEffect(() => {
    if (open) listRef.current?.focus();
  }, [open]);
  useEffect(() => {
    if (!open) return;
    listRef.current
      ?.querySelector<HTMLElement>(`[data-index="${active}"]`)
      ?.scrollIntoView({ block: "nearest" });
  }, [open, active]);

  const onButtonKey = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      openList();
    }
  };

  const onListKey = (e: React.KeyboardEvent) => {
    const last = options.length - 1;
    switch (e.key) {
      case "ArrowDown":
        e.preventDefault();
        setActive((a) => Math.min(a + 1, last));
        break;
      case "ArrowUp":
        e.preventDefault();
        setActive((a) => Math.max(a - 1, 0));
        break;
      case "Home":
        e.preventDefault();
        setActive(0);
        break;
      case "End":
        e.preventDefault();
        setActive(last);
        break;
      case "Enter":
      case " ":
        e.preventDefault();
        choose(active);
        break;
      case "Escape":
        e.preventDefault();
        close(true);
        break;
      case "Tab":
        close(false);
        break;
      default:
        if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
          // Type-ahead: keys within 700ms extend the prefix.
          const t = typed.current;
          const now = Date.now();
          t.text = (now - t.at < 700 ? t.text : "") + e.key.toLowerCase();
          t.at = now;
          const i = options.findIndex((o) => o.label.toLowerCase().startsWith(t.text));
          if (i !== -1) setActive(i);
        }
    }
  };

  // Options arrive already ordered; a heading is emitted when the group changes.
  let lastGroup: string | undefined;
  return (
    <>
      <button
        ref={buttonRef}
        type="button"
        role="combobox"
        aria-label={ariaLabel}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        disabled={disabled}
        onClick={() => (open ? close(false) : openList())}
        onKeyDown={onButtonKey}
        className="bg-[#11161d] border border-[#29323d] border-solid flex h-[36px] items-center justify-between gap-[8px] px-[12px] rounded-[4px] shrink-0 w-full cursor-pointer hover:border-[#3a4655] focus-visible:outline focus-visible:outline-1 focus-visible:outline-[#79d9ee] disabled:cursor-default"
        data-name="Selection"
      >
        <span className="font-mono leading-[1.4] text-[#e7edf3] text-[12px] whitespace-nowrap overflow-hidden text-ellipsis">
          {display}
        </span>
        <img
          alt=""
          className={`block shrink-0 size-[12px] max-w-none transition-transform ${open ? "rotate-180" : ""}`}
          src={imgChevronDown}
        />
      </button>
      {open && pos
        ? createPortal(
            <div
              ref={listRef}
              id={listId}
              role="listbox"
              tabIndex={-1}
              aria-label={ariaLabel}
              aria-activedescendant={`${listId}-${active}`}
              onKeyDown={onListKey}
              style={{ left: pos.left, top: pos.top, width: pos.width }}
              className="fixed z-50 max-h-[320px] overflow-y-auto bg-[#11161d] border border-[#29323d] border-solid rounded-[4px] py-[4px] shadow-[0_8px_24px_rgba(0,0,0,0.5)] outline-none"
            >
              {options.map((o, i) => {
                const heading = o.group !== undefined && o.group !== lastGroup ? o.group : null;
                lastGroup = o.group;
                const selected = o.value === value;
                return (
                  <div key={o.value} role="presentation">
                    {heading ? (
                      <div
                        role="presentation"
                        className="px-[12px] pt-[8px] pb-[3px] font-sans text-[10px] uppercase tracking-wide text-[#94a3b3]"
                      >
                        {heading}
                      </div>
                    ) : null}
                    <div
                      id={`${listId}-${i}`}
                      role="option"
                      aria-selected={selected}
                      data-index={i}
                      data-value={o.value}
                      onMouseEnter={() => setActive(i)}
                      onClick={() => choose(i)}
                      className={`flex items-center justify-between gap-[8px] px-[12px] py-[5px] cursor-pointer ${
                        selected ? "bg-[#163b47]" : i === active ? "bg-[#1b2531]" : ""
                      } ${o.dim ? "opacity-60" : ""}`}
                    >
                      <div className="min-w-0 flex flex-col">
                        <span
                          className={`font-mono text-[12px] leading-[1.4] whitespace-nowrap ${
                            selected ? "text-[#79d9ee]" : "text-[#e7edf3]"
                          }`}
                        >
                          {o.label}
                          {o.tag ? (
                            <span className="ml-[6px] font-sans text-[9px] uppercase text-[#94a3b3]">
                              {o.tag}
                            </span>
                          ) : null}
                        </span>
                        {o.secondary ? (
                          <span className="font-mono text-[10px] leading-[1.3] text-[#94a3b3] whitespace-nowrap">
                            {o.secondary}
                          </span>
                        ) : null}
                      </div>
                      {o.meta ? (
                        <span className="font-mono text-[10px] text-[#94a3b3] whitespace-nowrap shrink-0">
                          {o.meta}
                        </span>
                      ) : null}
                    </div>
                  </div>
                );
              })}
            </div>,
            document.body,
          )
        : null}
    </>
  );
}
