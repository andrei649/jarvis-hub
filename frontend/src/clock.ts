/* H284 — the owner's clock in the page: the hub's time zone (Settings, general.timezone) and the page's
   language, whatever computer or phone shows the page. The hub tells its zone with the dashboard answer;
   until then, and without a hub, it is the browser's own. Every date and hour a person reads goes through
   here (src/test/owner-clock.test.tsx fails on one that does not). Nerva Workspace is not part of it: each
   company there has a clock of its own. */

/** A Date, milliseconds since 1970, or a date in a form Date.parse reads. */
export type When = Date | number | string;
type Options = Intl.DateTimeFormatOptions;
export type ClockParts = { year: number; month: number; day: number; hour: number; minute: number; second: number;
  /** 0 is Sunday. */ weekday: number };

let zone: string | undefined;
let locale: string | undefined;
const made = new Map<string, Intl.DateTimeFormat>();

const localeOf = (lang?: string): string | undefined => (lang === undefined ? locale : lang === 'ro' ? 'ro-RO' : 'en-GB');

/** The hub's zone. A name this browser does not know changes nothing. */
export function setOwnerZone(name: unknown): void {
  if (typeof name !== 'string' || !name || name === zone) return;
  try { new Intl.DateTimeFormat('en-GB', { timeZone: name }); zone = name; made.clear(); } catch { /* the last good one stays */ }
}

export const ownerZone = (): string | undefined => zone;

/** The zone names this browser knows, for the setting's list. */
export const knownZones = (): string[] => (Intl as { supportedValuesOf?: (key: string) => string[] }).supportedValuesOf?.('timeZone') ?? [];

/** The page's language, for every date that is written without naming one. */
export function setClockLanguage(lang: string): void { locale = localeOf(lang); }

/** Back to the browser's own clock and language (tests). */
export function resetClock(): void { zone = locale = undefined; made.clear(); }

function formatter(options: Options, tag: string | undefined): Intl.DateTimeFormat {
  const key = `${tag} ${JSON.stringify(options)}`;
  let found = made.get(key);
  if (!found) made.set(key, found = new Intl.DateTimeFormat(tag, { ...options, timeZone: zone }));
  return found;
}

const instant = (when: When): Date => (when instanceof Date ? when : new Date(when));

/** *when* in words, on the owner's clock; "" for something that is no time. */
export function show(when: When, options: Options, lang?: string): string {
  const at = instant(when);
  return Number.isNaN(at.getTime()) ? '' : formatter(options, localeOf(lang)).format(at);
}

/** The parts of *when* by name (weekday, day, month), for a sentence in an order of its own. */
export function showParts(when: When, options: Options, lang?: string): Record<string, string> {
  return Object.fromEntries(formatter(options, localeOf(lang)).formatToParts(instant(when)).map((part) => [part.type, part.value]));
}

const DAY: Options = { year: 'numeric', month: 'numeric', day: 'numeric' };
const HOUR: Options = { hour: 'numeric', minute: 'numeric', second: 'numeric' };
export const showDateTime = (when: When, lang?: string): string => show(when, { ...DAY, ...HOUR }, lang);
export const showDate = (when: When, lang?: string): string => show(when, DAY, lang);
/** With the seconds. */
export const showTime = (when: When, lang?: string): string => show(when, HOUR, lang);
/** "UTC+02:00": which of the two an hour is that comes twice. */
export const showOffset = (when: When): string => (showParts(when, { hour: 'numeric', timeZoneName: 'longOffset' }, 'en').timeZoneName ?? '').replace('GMT', 'UTC');
/** A timestamp the hub stored (ISO text, in UTC when it names no zone), in words; other text comes back as it is. */
export function showStamp(at: unknown, lang?: string): string {
  const text = typeof at === 'string' ? at.trim() : '';
  const plain = /^(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d(?::\d\d(?:\.\d+)?)?)$/.exec(text);
  const moment = plain ? `${plain[1]}T${plain[2]}Z` : /^\d{4}-\d\d-\d\d[T ]\d\d:/.test(text) ? text.replace(' ', 'T') : '';
  return (moment && showDateTime(moment, lang)) || (at == null ? '' : String(at));
}
/** "10:50". */
export const showHour = (when: When): string => { const p = onOwnerClock(when); return `${two(p.hour)}:${two(p.minute)}`; };

/** What the owner's clock and calendar say at *when*. */
export function onOwnerClock(when: When = Date.now()): ClockParts {
  const at = instant(when);
  if (!zone || Number.isNaN(at.getTime())) {
    return { year: at.getFullYear(), month: at.getMonth() + 1, day: at.getDate(), hour: at.getHours(), minute: at.getMinutes(),
      second: at.getSeconds(), weekday: at.getDay() };
  }
  const read = Object.fromEntries(formatter({ ...DAY, ...HOUR, hourCycle: 'h23' }, 'en-US').formatToParts(at)
    .map((part) => [part.type, Number(part.value)]));
  return { year: read.year, month: read.month, day: read.day, hour: read.hour, minute: read.minute, second: read.second,
    weekday: new Date(Date.UTC(read.year, read.month - 1, read.day)).getUTCDay() };
}

/** Whether both fall on one day of the owner's. */
export function sameDay(a: When, b: When): boolean {
  const [x, y] = [onOwnerClock(a), onOwnerClock(b)];
  return x.day === y.day && x.month === y.month && x.year === y.year;
}

/** The minutes since midnight on the owner's clock. */
export const dayMinutes = (when: When): number => { const p = onOwnerClock(when); return p.hour * 60 + p.minute; };

/** How far the owner's clock is ahead of UTC at *at*, in milliseconds. */
function ahead(at: number): number {
  const p = onOwnerClock(at);
  return Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second) - Math.floor(at / 1000) * 1000;
}

/** The moment (milliseconds) at which the owner's clock shows *hour*:*minute* on the day of *day*: the
    first of two when the clock goes back, and as much later as the clock jumps for an hour it skips. */
export function momentOn(day: When, hour: number, minute: number): number {
  const { year, month, day: date } = onOwnerClock(day);
  if (!zone) return new Date(year, month - 1, date, hour, minute).getTime();
  const wanted = Date.UTC(year, month - 1, date, hour, minute);
  const before = ahead(wanted - 86_400_000);
  const after = ahead(wanted - before);
  return after !== before && ahead(wanted - after) === after ? wanted - after : wanted - before;
}

export const two = (n: number): string => String(n).padStart(2, '0');
