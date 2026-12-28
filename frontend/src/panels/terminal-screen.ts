/* The screen of a terminal (H138): what a program wrote, as rows of cells with a colour each.

   It obeys what command-line programs commonly write: colours, carriage return, backspace, tab, moving the cursor,
   erasing a line or the screen. Titles, links, questions to the terminal and everything else it does not know are
   dropped, and nothing it was sent ever goes back to the hub. A long line is not cut: the page wraps it, so it also
   fits after the page changed its width.

   A row that changes is a new array and one that does not is the same, so a page draws only what is new. */

export type Style = Readonly<{ fg?: string; bg?: string; bold?: true; dim?: true; italic?: true; under?: true; strike?: true; swap?: true }>;
export type Cell = Readonly<{ ch: string; st: Style | null }>;
export type Row = readonly Cell[];

export const MAX_ROWS = 3_000;
const MAX_COLS = 4_000;
const BLANK: Cell = { ch: ' ', st: null };
/* A sequence that is not at its end yet, at the end of what came. */
const OPEN = /\x1b(?:\[[0-?]*[ -/]*|[\]PX^_][^\x07\x1b]*\x1b?|[ -/]*)?$/;
/* One whole sequence: a command with numbers, a text for the terminal, a charset, a single letter. */
const SEQUENCE = /\x1b(?:\[([0-?]*)[ -/]*([@-~])|[\]PX^_]([^\x07\x1b]*)(?:\x07|\x1b\\)?|[ -/]+[0-~]|([0-~]))/y;

/* The sixteen colours in the colours of the theme, so they can be read on every one. */
const NAMED = ['var(--ink-2)', 'var(--red)', 'var(--green)', 'var(--amber)', 'var(--accent)', 'var(--violet)', 'var(--accent-light)', 'var(--ink)'];
const mixed = (r: number, g: number, b: number) => `color-mix(in oklab, rgb(${r} ${g} ${b}) 62%, var(--ink))`;

function indexed(n: number): string {
  if (n < 16) return NAMED[n % 8];
  if (n >= 232) { const grey = 8 + (n - 232) * 10; return mixed(grey, grey, grey); }
  const step = (v: number) => (v ? 55 + v * 40 : 0);
  return mixed(step(Math.floor((n - 16) / 36)), step(Math.floor((n - 16) / 6) % 6), step((n - 16) % 6));
}

const byte = (n: number | undefined) => Math.max(0, Math.min(255, n ?? 0));

export class Screen {
  rows: Row[] = [];
  /** How many rows went away at the front: row i is the (first + i)th there ever was. */
  first = 0;
  /** A program asked for the whole screen for itself. */
  whole = false;
  private top = 0;
  private row = 0;
  private col = 0;
  private style: Style | null = null;
  private saved: [number, number] = [0, 0];
  private rest = '';
  private fresh = new Set<Row>();

  constructor(public height = 24) {}

  /** The same screen, to be written on without changing this one. */
  copy(): Screen {
    const other = new Screen(this.height);
    Object.assign(other, this, { rows: this.rows.slice(), fresh: new Set<Row>() });
    return other;
  }

  write(text: string): this {
    this.fresh = new Set();
    let all = this.rest + text;
    const open = OPEN.exec(all.slice(-4_096));
    this.rest = open ? open[0] : '';
    if (open) all = all.slice(0, all.length - open[0].length);
    for (let i = 0; i < all.length;) {
      const code = all.charCodeAt(i);
      if (code === 0x1b) {
        SEQUENCE.lastIndex = i;
        const found = SEQUENCE.exec(all);
        if (!found) { i += 1; continue; }
        if (found[2]) this.command(found[1], found[2]);
        else if (found[3] === 'nerva;below') this.below();
        else if (found[4]) this.letter(found[4]);
        i = SEQUENCE.lastIndex;
      } else if (code < 32 || code === 127) {
        this.control(code);
        i += 1;
      } else {
        const ch = String.fromCodePoint(all.codePointAt(i)!);
        this.put(ch);
        i += ch.length;
      }
    }
    return this;
  }

  private control(code: number) {
    if (code === 10 || code === 11 || code === 12) this.down();
    else if (code === 13) this.col = 0;
    else if (code === 8) this.col = Math.max(0, this.col - 1);
    else if (code === 9) this.col = Math.min(MAX_COLS, (Math.floor(this.col / 8) + 1) * 8);
  }

  /** The row the cursor is in, to be changed. */
  private mine(): Cell[] {
    while (this.rows.length <= this.row) this.rows.push([]);
    let cells = this.rows[this.row] as Cell[];
    if (!this.fresh.has(cells)) {
      cells = cells.slice();
      this.fresh.add(cells);
      this.rows[this.row] = cells;
    }
    return cells;
  }

  private put(ch: string) {
    if (this.col >= MAX_COLS) this.down();
    const cells = this.mine();
    while (cells.length < this.col) cells.push(BLANK);
    cells[this.col] = { ch, st: this.style };
    this.col += 1;
  }

  /** The end of a line. A program that writes only this means the start of the next one too: its terminal adds that. */
  private down() {
    this.row += 1;
    this.col = 0;
    while (this.rows.length < this.row) this.rows.push([]);
    if (this.row >= this.top + this.height) this.top = this.row - this.height + 1;
    this.shorten();
  }

  private shorten() {
    const over = this.rows.length - MAX_ROWS;
    if (over <= 0) return;
    this.rows.splice(0, over);
    this.first += over;
    this.top = Math.max(0, this.top - over);
    this.row = Math.max(0, this.row - over);
  }

  private below() {
    this.whole = false;
    this.row = this.rows.length;
    while (this.row > 0 && !this.rows[this.row - 1].length) this.row -= 1;
    this.col = 0;
    if (this.row >= this.top + this.height) this.top = this.row - this.height + 1;
  }

  private to(row: number, col: number) {
    this.row = this.top + Math.max(0, Math.min(this.height - 1, row));
    this.col = Math.max(0, Math.min(MAX_COLS, col));
  }

  private letter(letter: string) {
    if (letter === '7') this.saved = [this.row - this.top, this.col];
    else if (letter === '8') this.to(...this.saved);
    else if (letter === 'M') this.row = Math.max(this.top, this.row - 1);
    else if (letter === 'c') { this.style = null; this.clear(); this.to(0, 0); }
  }

  /** An empty screen; what was on it goes up to be scrolled to. */
  private clear() {
    const at = this.row - this.top;
    let used = this.rows.length;
    while (used > this.top && !this.rows[used - 1].length) used -= 1;
    this.rows.length = used;
    this.top = used;
    this.row = used + at;
  }

  private command(given: string, letter: string) {
    if (given.startsWith('?')) {
      if (/^\?(?:1049|1047|47)$/.test(given) && (letter === 'h' || letter === 'l')) {
        this.whole = letter === 'h';
        this.clear();
      }
      return;
    }
    if (/^[<=>]/.test(given)) return;
    const n = given.split(/[;:]/).map((part) => (part === '' ? undefined : Math.min(Number(part), 100_000)));
    const by = Math.max(1, n[0] ?? 1);
    const at = this.row - this.top;
    if (letter === 'm') this.colour(n);
    else if (letter === 'A') this.to(at - by, this.col);
    else if (letter === 'B' || letter === 'e') this.to(at + by, this.col);
    else if (letter === 'C' || letter === 'a') this.to(at, this.col + by);
    else if (letter === 'D') this.to(at, this.col - by);
    else if (letter === 'E') this.to(at + by, 0);
    else if (letter === 'F') this.to(at - by, 0);
    else if (letter === 'G' || letter === '`') this.to(at, by - 1);
    else if (letter === 'd') this.to(by - 1, this.col);
    else if (letter === 'H' || letter === 'f') this.to(by - 1, (n[1] ?? 1) - 1);
    else if (letter === 's') this.saved = [at, this.col];
    else if (letter === 'u') this.to(...this.saved);
    else if (letter === 'K') this.erase(n[0] ?? 0);
    else if (letter === 'J') this.eraseScreen(n[0] ?? 0);
    else if (letter === 'P') { if (this.rows[this.row]) this.mine().splice(this.col, by); }
    else if (letter === '@') { if ((this.rows[this.row]?.length ?? 0) > this.col) this.mine().splice(this.col, 0, ...Array<Cell>(Math.min(by, MAX_COLS)).fill(BLANK)); }
    else if (letter === 'X') { const cells = this.mine(); for (let i = this.col; i < Math.min(cells.length, this.col + by); i += 1) cells[i] = BLANK; }
  }

  private erase(what: number) {
    if (!this.rows[this.row]?.length) return;
    const cells = this.mine();
    if (what === 0) cells.length = Math.min(cells.length, this.col);
    else if (what === 1) for (let i = 0; i <= Math.min(this.col, cells.length - 1); i += 1) cells[i] = BLANK;
    else if (what === 2) cells.length = 0;
  }

  private eraseScreen(what: number) {
    if (what === 0) { this.erase(0); this.rows.length = Math.min(this.rows.length, this.row + 1); }
    else if (what === 1) { this.erase(1); for (let i = this.top; i < Math.min(this.row, this.rows.length); i += 1) this.rows[i] = []; }
    else if (what === 2) this.clear();
    else if (what === 3) {
      this.rows.splice(0, this.top);
      this.first += this.top;
      this.row -= this.top;
      this.top = 0;
    }
  }

  private colour(n: (number | undefined)[]) {
    let st: Record<string, unknown> = { ...this.style };
    for (let i = 0; i < n.length; i += 1) {
      const v = n[i] ?? 0;
      if (v === 0) st = {};
      else if (v === 1) st.bold = true;
      else if (v === 2) st.dim = true;
      else if (v === 3) st.italic = true;
      else if (v === 4) st.under = true;
      else if (v === 7) st.swap = true;
      else if (v === 9) st.strike = true;
      else if (v === 22) { delete st.bold; delete st.dim; }
      else if (v === 23) delete st.italic;
      else if (v === 24) delete st.under;
      else if (v === 27) delete st.swap;
      else if (v === 29) delete st.strike;
      else if (v === 39) delete st.fg;
      else if (v === 49) delete st.bg;
      else if (v >= 30 && v <= 37) st.fg = NAMED[v - 30];
      else if (v >= 40 && v <= 47) st.bg = NAMED[v - 40];
      else if (v >= 90 && v <= 97) st.fg = NAMED[v - 90];
      else if (v >= 100 && v <= 107) st.bg = NAMED[v - 100];
      else if (v === 38 || v === 48) {
        const key = v === 38 ? 'fg' : 'bg';
        if (n[i + 1] === 5) { st[key] = indexed(byte(n[i + 2])); i += 2; }
        else if (n[i + 1] === 2) { st[key] = mixed(byte(n[i + 2]), byte(n[i + 3]), byte(n[i + 4])); i += 4; }
      }
    }
    this.style = Object.keys(st).length ? (st as Style) : null;
  }
}

export const rowText = (row: Row) => row.map((cell) => cell.ch).join('').trimEnd();

/** The row in pieces of one look each. */
export function pieces(row: Row): { text: string; st: Style | null }[] {
  const out: { text: string; st: Style | null }[] = [];
  for (const cell of row) {
    const last = out[out.length - 1];
    if (last && last.st === cell.st) last.text += cell.ch;
    else out.push({ text: cell.ch, st: cell.st });
  }
  return out;
}
