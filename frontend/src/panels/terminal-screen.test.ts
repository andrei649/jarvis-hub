/* H138 — what a program writes, as a terminal shows it. */
import { describe, expect, it } from 'vitest';
import { MAX_ROWS, Screen, pieces, rowText } from './terminal-screen';

const text = (screen: Screen) => screen.rows.map(rowText);

describe('the screen of a terminal', () => {
  it.each([
    ['a line and the start of the next', 'one\r\ntwo\r\n', ['one', 'two']],
    ['a line that is written over', '10%\r 55%\r100% \r\n', ['100%']],
    ['a letter taken back', 'abd\bc\n', ['abc']],
    ['a line erased from the cursor on', 'downloading\rdone\x1b[K\n', ['done']],
    ['the line above written again', 'a: 1\nb: 1\n\x1b[2A\ra: 2\x1b[K\n\x1b[1B', ['a: 2', 'b: 1']],
    ['a place on the screen', '\x1b[2;3Hx\x1b[1;1Hy', ['y', '  x']],
    ['tabs', 'a\tb\n', ['a       b']],
    ['a letter of two units', '\u{1f600}!\n', ['\u{1f600}!']],
  ])('obeys %s', (_what, written, rows) => {
    const got = text(new Screen().write(written));
    while (got.length && !got[got.length - 1]) got.pop();
    expect(got).toEqual(rows);
  });

  it('drops titles, links, questions and pictures, also when they come in two parts', () => {
    const screen = new Screen();
    for (const part of ['\x1b]0;own', 'ed\x07a\x1b]8;;https://x.example\x1b\\b\x1b]8;;\x1b\\', '\x1b[6n\x1b[>c\x1bP1;2q#0\x1b\\c\x1b(Bd\x1b', '[3', '1me\x1b[0m'] ) screen.write(part);
    expect(text(screen)).toEqual(['abcde']);
    expect(pieces(screen.rows[0]).map((p) => [p.text, p.st?.fg])).toEqual([['abcd', undefined], ['e', 'var(--red)']]);
  });

  it('gives a colour to what is written in it, of sixteen, of 256 and of all', () => {
    const [one, two, three, four] = pieces(new Screen().write('\x1b[1;32mok\x1b[38;5;196mred\x1b[48;2;1;2;3mdark\x1b[0mplain').rows[0]);
    expect([one.st, two.st?.fg, two.st?.bold, three.st?.bg, four.st]).toEqual([{ bold: true, fg: 'var(--green)' },
      'color-mix(in oklab, rgb(255 0 0) 62%, var(--ink))', true, 'color-mix(in oklab, rgb(1 2 3) 62%, var(--ink))', null]);
  });

  it('is written on in a copy without changing, and shares the rows that did not change', () => {
    const kept = new Screen().write('one\ntwo\n');
    const next = kept.copy().write('name? ');
    expect([text(kept).filter(Boolean), text(next)]).toEqual([['one', 'two'], ['one', 'two', 'name?']]);
    expect(next.rows[0]).toBe(kept.rows[0]);
  });

  it('keeps what was on it when a program empties the screen, and goes on below it afterwards', () => {
    const screen = new Screen(4).write('before\n\x1b[2J\x1b[H\x1b[?1049hfull\x1b[1;1H');
    expect(screen.whole).toBe(true);
    screen.write('\x1b]nerva;below\x07ended\n');
    expect([text(screen).filter(Boolean), screen.whole]).toEqual([['before', 'full', 'ended'], false]);
    expect(text(screen.write('\x1b[2J\x1b[3J\x1b[Hnew')).filter(Boolean)).toEqual(['new']);
  });

  it('keeps a number of rows, and counts the ones that went', () => {
    const screen = new Screen().write(Array.from({ length: MAX_ROWS + 50 }, (_, i) => `row ${i}\n`).join(''));
    expect(screen.rows.length).toBeLessThanOrEqual(MAX_ROWS);
    expect(rowText(screen.rows[0])).toBe(`row ${screen.first}`);
    expect(() => screen.write('\x1b[999999999C\x1b[99999@x\x1b[999999999;999999999Hy')).not.toThrow();
  });
});
