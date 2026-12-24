/* What sits on what on a page, measured. Playwright serializes `measureStacking` into the page, so
   it uses nothing from outside itself. */

export interface Stacking {
  /** How many controls and words were compared: a page that drew nothing cannot pass by silence. */
  compared: number;
  /** Controls or words that share screen space although neither contains the other. */
  overlaps: string[];
  /** Controls that reach past the side of the screen and cannot be scrolled to. */
  cut: string[];
  /** Controls on screen whose middle is under something else, so a press there misses them. */
  covered: string[];
}

export function measureStacking(): Stacking {
  type Box = { left: number; top: number; right: number; bottom: number };
  const SLACK = 1.5;
  const box = (r: DOMRect): Box => ({ left: r.left, top: r.top, right: r.right, bottom: r.bottom });
  const meet = (a: Box, b: Box): Box => ({
    left: Math.max(a.left, b.left), top: Math.max(a.top, b.top), right: Math.min(a.right, b.right), bottom: Math.min(a.bottom, b.bottom),
  });
  const real = (b: Box, by = 0) => b.right - b.left > by && b.bottom - b.top > by;
  const CONTROL = 'button, a[href], input, textarea, select, summary';

  /** The nearest ancestor that cuts this element's box: a scrolling region, or the document. */
  const clipOf = (el: Element): Element => {
    for (let up = el.parentElement; up; up = up.parentElement) {
      const s = getComputedStyle(up);
      if (s.overflowX !== 'visible' || s.overflowY !== 'visible') return up;
    }
    return document.documentElement;
  };
  /** The part of a box that its clipping ancestors leave on screen. */
  const shown = (b: Box, el: Element): Box => {
    let out = b;
    for (let clip = clipOf(el); clip !== document.documentElement; clip = clipOf(clip)) out = meet(out, box(clip.getBoundingClientRect()));
    return out;
  };
  const words = (el: Element): Box | null => {
    let out: Box | null = null;
    for (const node of Array.from(el.childNodes)) {
      if (node.nodeType !== Node.TEXT_NODE || !node.textContent?.trim()) continue;
      const range = document.createRange();
      range.selectNodeContents(node);
      for (const r of Array.from(range.getClientRects())) {
        out = out ? { left: Math.min(out.left, r.left), top: Math.min(out.top, r.top), right: Math.max(out.right, r.right), bottom: Math.max(out.bottom, r.bottom) } : box(r);
      }
    }
    // Cut text (an ellipsis, or words for screen readers only, in a 1px box) is as large as its box.
    return out && getComputedStyle(el).overflowX !== 'visible' ? meet(out, box(el.getBoundingClientRect())) : out;
  };

  const items = Array.from(document.querySelectorAll('#root *')).flatMap((el) => {
    if (!el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) return [];
    const full = el.matches(CONTROL) ? box(el.getBoundingClientRect()) : words(el);
    if (!full || !real(full, 2)) return [];
    const clip = clipOf(el);
    const label = (el.getAttribute('aria-label') || el.textContent || el.getAttribute('placeholder') || '').trim().replace(/\s+/g, ' ').slice(0, 40);
    return [{ el, full, clip, seen: shown(full, el), control: el.matches(CONTROL), name: `${el.tagName.toLowerCase()} "${label}"` }];
  });

  const overlaps: string[] = [];
  items.forEach((a, i) => {
    for (const b of items.slice(i + 1)) {
      if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
      // Inside one scrolling region both scroll together, so what is below the fold counts too.
      const over = a.clip === b.clip ? meet(a.full, b.full) : meet(a.seen, b.seen);
      if (real(over, SLACK)) overlaps.push(`${a.name} and ${b.name} by ${Math.round(over.right - over.left)}x${Math.round(over.bottom - over.top)}px`);
    }
  });
  const wide = document.documentElement.clientWidth;
  const cut = items.filter((item) => {
    if (!item.control) return false;
    for (let up = item.clip; up !== document.documentElement; up = clipOf(up)) {
      if (/auto|scroll/.test(getComputedStyle(up).overflowX) && up.scrollWidth > up.clientWidth + 1) return false;
    }
    return item.full.left < -SLACK || item.full.right > wide + SLACK;
  }).map((item) => `${item.name} ${Math.round(item.full.left)}..${Math.round(item.full.right)} of ${wide}`);
  const covered = items.filter((item) => {
    const x = (item.full.left + item.full.right) / 2;
    const y = (item.full.top + item.full.bottom) / 2;
    const { seen } = item;
    if (!item.control || x <= seen.left || x >= seen.right || y <= seen.top || y >= seen.bottom) return false;
    const hit = document.elementFromPoint(x, y);
    return !!hit && !item.el.contains(hit) && !hit.contains(item.el) && !hit.closest('label')?.contains(item.el);
  }).map((item) => item.name);
  return { compared: items.length, overlaps, cut, covered };
}
