// Cross-chart hover store and readout card. State lives outside React so
// plots re-render only on bucket changes while the readout tracks the pointer.

import {
  createContext,
  FocusEvent,
  MouseEvent,
  PointerEvent,
  KeyboardEvent as ReactKeyboardEvent,
  ReactNode,
  RefObject,
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useSyncExternalStore,
} from "react";
import s from "./ciMetrics.module.css";

export interface ReadoutRow {
  swatch?: string;
  label: string;
  value: string;
}

// A small table under the rows: the same columns on every row, so that
// figures are read down a column. The first column names the rows.
export interface ReadoutTable {
  // A column of names (`text`) is set left; one of figures, right.
  head: { label: string; text?: boolean }[];
  // A row that holds nothing (a count of zero) is `faint`.
  rows: { cells: ReactNode[]; faint?: boolean; swatch?: string }[];
}

// Readout payload; limits are shown on the plot, never repeated here.
export interface ReadoutContent {
  time?: string;
  rows: ReadoutRow[];
  table?: ReadoutTable;
  facts?: string[];
  note?: string;
}

interface Box {
  left: number;
  top: number;
  width: number;
  height: number;
}

type Shown =
  | { kind: "comparison"; content: ReactNode; box: Box }
  | {
      kind: "readout";
      content: ReadoutContent;
      x: number;
      y: number;
      box: Box;
    }
  | {
      kind: "words";
      title: string;
      words: string;
      box: Box;
      // Place beside a small icon rather than below a title.
      beside: boolean;
    };

export class HoverStore {
  index: number | null = null;
  plot: string | null = null;
  shown: Shown | null = null;
  // Only the owner that opened the readout clears it on unmount.
  private owner: unknown = null;
  // Separate channels so pointer movement within one bucket wakes only the
  // readout, not every plot.
  private bucketListeners = new Set<() => void>();
  private shownListeners = new Set<() => void>();

  subscribe = (listener: () => void) => {
    this.bucketListeners.add(listener);
    return () => {
      this.bucketListeners.delete(listener);
    };
  };

  subscribeShown = (listener: () => void) => {
    this.shownListeners.add(listener);
    return () => {
      this.shownListeners.delete(listener);
    };
  };

  private set(
    plot: string | null,
    index: number | null,
    shown: Shown | null,
    owner: unknown
  ) {
    const moved = this.plot !== plot || this.index !== index;
    const changed = this.shown !== shown;
    this.plot = plot;
    this.index = index;
    this.shown = shown;
    this.owner = owner;
    if (moved) this.bucketListeners.forEach((listener) => listener());
    if (changed) this.shownListeners.forEach((listener) => listener());
  }

  // `index` is null for non-time marks; `content` runs only on bucket change.
  point(
    plot: string,
    index: number | null,
    at: { x: number; y: number; box: Box },
    content: () => ReadoutContent
  ) {
    const held =
      this.plot === plot &&
      this.index === index &&
      this.shown !== null &&
      this.shown.kind === "readout"
        ? this.shown.content
        : null;
    this.set(
      plot,
      index,
      { kind: "readout", content: held ?? content(), ...at },
      plot
    );
  }

  // A refresh can change the result under a stationary pointer or keyboard focus.
  refresh(plot: string, n: number, readout: (_i: number) => ReadoutContent) {
    const { index, shown } = this;
    if (plot !== this.plot || index === null || shown?.kind !== "readout")
      return;
    if (index >= n) return this.clear();
    this.set(plot, index, { ...shown, content: readout(index) }, plot);
  }

  define(
    owner: unknown,
    title: string,
    words: string,
    box: Box,
    beside: boolean
  ) {
    this.set(null, null, { kind: "words", title, words, box, beside }, owner);
  }

  compare(owner: unknown, content: ReactNode, box: Box) {
    this.set(null, null, { kind: "comparison", content, box }, owner);
  }

  clear() {
    this.set(null, null, null, null);
  }

  release(owner: unknown) {
    if (this.owner === owner && owner !== null) this.clear();
  }
}

interface HoverContextValue {
  store: HoverStore;
  root: RefObject<HTMLDivElement | null>;
}

const HoverContext = createContext<HoverContextValue | null>(null);

export function HoverProvider({
  store,
  root,
  children,
}: HoverContextValue & { children: ReactNode }) {
  // Stable context value so page renders do not re-render every plot.
  const value = useMemo(() => ({ store, root }), [store, root]);
  return (
    <HoverContext.Provider value={value}>{children}</HoverContext.Provider>
  );
}

function useHover(): HoverContextValue {
  const value = useContext(HoverContext);
  if (value === null) {
    throw new Error("useHover must be used within a HoverProvider");
  }
  return value;
}

const noIndex = () => null;
const notHere = () => false;

export function useHoverIndex(): number | null {
  const { store } = useHover();
  return useSyncExternalStore(store.subscribe, () => store.index, noIndex);
}

export function useHoverHere(plot: string): boolean {
  const { store } = useHover();
  return useSyncExternalStore(
    store.subscribe,
    () => store.plot === plot,
    notHere
  );
}

const boxOf = (el: Element): Box => {
  const rect = el.getBoundingClientRect();
  return {
    left: rect.left,
    top: rect.top,
    width: rect.width,
    height: rect.height,
  };
};

function useRelease(store: HoverStore, owner: unknown) {
  useEffect(() => () => store.release(owner), [store, owner]);
}

export function usePlotPointer(
  plot: string,
  n: number,
  readout: (_i: number) => ReadoutContent,
  label?: string
) {
  const { store } = useHover();
  useRelease(store, plot);
  useEffect(() => store.refresh(plot, n, readout), [store, plot, n, readout]);
  const focusAt = (el: HTMLElement, index: number) => {
    const box = boxOf(el);
    const i = Math.max(0, Math.min(n - 1, index));
    const x = box.left + ((i + 0.5) * box.width) / n;
    store.point(plot, i, { x, y: box.top + box.height / 2, box }, () =>
      readout(i)
    );
  };
  const point = (event: MouseEvent<HTMLElement>) => {
    // A plot inside a card that answers the pointer itself answers first.
    event.stopPropagation();
    const box = boxOf(event.currentTarget);
    // A plot with no box (hidden at this width) has no bucket anywhere.
    if (!box.width || n <= 0) return store.clear();
    const i = Math.max(
      0,
      Math.min(n - 1, Math.floor(((event.clientX - box.left) / box.width) * n))
    );
    store.point(plot, i, { x: event.clientX, y: event.clientY, box }, () =>
      readout(i)
    );
  };
  return {
    onPointerMove: point,
    onPointerLeave: (event?: PointerEvent<HTMLElement>) => {
      if (!label || event?.pointerType !== "touch") store.release(plot);
    },
    ...(label && {
      role: "group",
      tabIndex: 0,
      "aria-label": label,
      onClick: point,
      onFocus: (event: FocusEvent<HTMLElement>) => {
        if (event.currentTarget.matches(":focus-visible"))
          focusAt(event.currentTarget, n - 1);
      },
      onBlur: () => store.release(plot),
      onKeyDown: (event: ReactKeyboardEvent<HTMLElement>) => {
        if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
        event.preventDefault();
        const step = event.key === "ArrowLeft" ? -1 : 1;
        const held = store.plot === plot ? store.index : null;
        focusAt(
          event.currentTarget,
          held === null ? (step > 0 ? 0 : n - 1) : held + step
        );
      },
    }),
  };
}

// Pointer handlers for non-time marks (readout only, no cross-chart hand).
export function useStillPointer(plot: string, readout: () => ReadoutContent) {
  const { store } = useHover();
  useRelease(store, plot);
  return {
    onPointerMove: (event: PointerEvent<HTMLElement>) => {
      store.point(
        plot,
        null,
        { x: event.clientX, y: event.clientY, box: boxOf(event.currentTarget) },
        readout
      );
    },
    onPointerLeave: () => store.clear(),
  };
}

// A new reading on refresh must not leave an older comparison open.
export function useComparison(description: string, content: ReactNode) {
  const { store } = useHover();
  const owner = useMemo(() => ({ description }), [description]);
  useRelease(store, owner);
  const show = (event: { currentTarget: HTMLElement }) =>
    store.compare(owner, content, boxOf(event.currentTarget));
  const hide = () => store.release(owner);
  return {
    onPointerEnter: (event: PointerEvent<HTMLElement>) => {
      if (event.pointerType !== "touch") show(event);
    },
    onPointerLeave: (event: PointerEvent<HTMLElement>) => {
      if (event.pointerType !== "touch") hide();
    },
    onFocus: show,
    onClick: show,
    onBlur: hide,
  };
}

export function useDefine(title: string, words: string, beside = false) {
  const { store } = useHover();
  const owner = useRef({}).current;
  useRelease(store, owner);
  const show = (el: Element) =>
    store.define(owner, title, words, boxOf(el), beside);
  return {
    onPointerEnter: (event: PointerEvent<HTMLElement>) =>
      show(event.currentTarget),
    // Keep definition visible when inside a card with its own pointer handler.
    onPointerMove: (event: PointerEvent<HTMLElement>) =>
      event.stopPropagation(),
    onPointerLeave: () => store.clear(),
    onFocus: (event: FocusEvent<HTMLElement>) => show(event.currentTarget),
    onBlur: () => store.clear(),
  };
}

// Focusable label with hover/focus definition; hidden span supplies
// aria-describedby without polluting the heading's accessible name.
export function Tipped({
  title,
  words,
  className,
  children,
}: {
  title: string;
  words: string;
  className?: string;
  children: ReactNode;
}) {
  const handlers = useDefine(title, words);
  const id = useId();
  return (
    <span
      className={`${s.tipped} ${className ?? ""}`}
      tabIndex={0}
      aria-describedby={id}
      {...handlers}
    >
      {children}
      <span id={id} hidden>
        {words}
      </span>
    </span>
  );
}

function TipTable({ table }: { table: ReadoutTable }) {
  const side = (column: number) =>
    column === 0 || table.head[column]?.text ? s.tipText : undefined;
  return (
    <table className={s.tipTable}>
      <thead>
        <tr>
          {table.head.map((column, j) => (
            <th key={j} scope="col" className={side(j)}>
              {column.label}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {table.rows.map((row, i) => (
          <tr key={i} className={row.faint ? s.tipFaint : undefined}>
            {row.cells.map((cell, j) =>
              j === 0 ? (
                <th key={j} scope="row" className={side(j)}>
                  {row.swatch && (
                    <i className={`${s.sw} ${row.swatch}`} aria-hidden />
                  )}
                  {cell}
                </th>
              ) : (
                <td key={j} className={side(j)}>
                  {cell}
                </td>
              )
            )}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

// Floating readout/definition card. Readouts flip sides across the mark's
// midpoint and stay below its top edge so they never cover the card header.
export function Readout() {
  const { store, root } = useHover();
  const shown = useSyncExternalStore(
    store.subscribeShown,
    () => store.shown,
    () => null
  );
  useEffect(() => {
    const page = root.current?.ownerDocument;
    if (!page) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") store.clear();
    };
    const dismiss = () => {
      if (store.shown?.kind === "comparison") store.clear();
    };
    page.addEventListener("pointerdown", dismiss);
    page.defaultView?.addEventListener("resize", dismiss);
    page.addEventListener("keydown", onKey);
    return () => {
      page.removeEventListener("pointerdown", dismiss);
      page.defaultView?.removeEventListener("resize", dismiss);
      page.removeEventListener("keydown", onKey);
    };
  }, [store, root]);
  const tip = useRef<HTMLDivElement>(null);
  // Keep last content rendered while fading out.
  const last = useRef<Shown | null>(null);
  if (shown !== null) last.current = shown;
  const drawn = shown ?? last.current;

  useLayoutEffect(() => {
    const el = tip.current;
    const frame = root.current;
    if (!el || !frame || shown === null) return;
    const origin = frame.getBoundingClientRect();
    const width = el.offsetWidth;
    const height = el.offsetHeight;
    let left: number;
    let top: number;
    if (shown.kind === "readout") {
      const x = shown.x - origin.left;
      const y = shown.y - origin.top;
      const rightHalf = shown.x > shown.box.left + shown.box.width / 2;
      left = rightHalf ? x - 14 - width : x + 14;
      if (left < 8) left = x + 14;
      if (left + width > frame.offsetWidth - 8) left = x - 14 - width;
      top = Math.max(shown.box.top - origin.top - 4, y - height / 2);
    } else if (shown.kind === "comparison") {
      const box = shown.box;
      const bottom = box.top + box.height;
      const screen = frame.ownerDocument.documentElement.clientHeight;
      left = Math.min(
        box.left + (box.width - width) / 2 - origin.left,
        frame.offsetWidth - width - 8
      );
      top =
        (bottom + height + 18 > screen && box.top > screen - bottom
          ? box.top - height - 10
          : bottom + 10) - origin.top;
    } else {
      const box = shown.box;
      left = Math.min(
        shown.beside
          ? box.left + box.width - origin.left + 10
          : box.left - origin.left,
        frame.offsetWidth - width - 8
      );
      top = shown.beside
        ? box.top - origin.top - 9
        : box.top + box.height - origin.top + 8;
    }
    el.style.transform = `translate(${Math.max(8, left)}px, ${Math.max(
      8,
      top
    )}px)`;
  }, [shown, root]);

  return (
    <div
      ref={tip}
      className={`${s.tip} ${shown !== null ? s.tipOn : ""} ${
        drawn?.kind === "words" ? s.tipWords : ""
      } ${drawn?.kind === "readout" && drawn.content.table ? s.tipWide : ""} ${
        drawn?.kind === "comparison" ? s.comparison : ""
      }`}
      role="status"
      aria-live="off"
    >
      {drawn?.kind === "comparison" && drawn.content}
      {drawn?.kind === "words" && (
        <>
          {drawn.title && <b className={s.tipHead}>{drawn.title}</b>}
          {drawn.words}
        </>
      )}
      {drawn?.kind === "readout" && (
        <>
          {drawn.content.time && (
            <div className={s.tipTime}>{drawn.content.time}</div>
          )}
          {drawn.content.rows.map((row, i) => (
            <div key={i} className={s.tipRow}>
              <span className={s.tipLabel}>
                {row.swatch && (
                  <i className={`${s.sw} ${row.swatch}`} aria-hidden />
                )}
                <span>{row.label}</span>
              </span>
              <span className={s.tipValue}>{row.value}</span>
            </div>
          ))}
          {drawn.content.table && <TipTable table={drawn.content.table} />}
          {drawn.content.facts && drawn.content.facts.length > 0 && (
            <div className={s.tipFacts}>{drawn.content.facts.join(" · ")}</div>
          )}
          {drawn.content.note && (
            <div className={s.tipNote}>{drawn.content.note}</div>
          )}
        </>
      )}
    </div>
  );
}
