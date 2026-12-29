/* Tell a person who talks over Nerva from Nerva's own voice in the microphone (H527).

   The browser's echo canceller helps, but it can be absent, weak, or unaware of the sound that
   plays. So the detector is told how loud Nerva's own sound is at each moment and works out from
   that what the microphone must be hearing of it: how much later it arrives, how loud it comes
   back, how long the room rings after it. Only sound well above that is somebody else.

   `agents/core/voice/echo_guard.py` is the same detector for the hub's own microphone; both are
   held to the cases in `test/barge-cases.json`, so a change here must land there too.

   Levels are the root mean square of a slice of sound, 0 to 1. Pure: no audio device, no clock. */

export const BARGE_MS = 360;       // over-talk must last this long (a cough or a door is shorter)
export const STEP_MS = 40;
const FLOOR = 0.03;                // quieter than this is nobody who talks to the microphone
const BLIND_FLOOR = 0.09;          // the bar when nobody can say how loud Nerva's own sound is: speak up
const BLIND_CEILING = 0.3;         // it also rises with the loudest of what was heard, up to here
const MAX_DELAY_MS = 600;          // device buffers, a wireless speaker, the room
const AUDIBLE = 0.01;
const RINGS = 0.7;                 // what the room keeps of a sound after 40 ms
const MARGIN = 1.5;                // room for echo above the loudest that came back so far
const EARLY = 0.85;                // the share of the bar that is already "maybe somebody"
const FOLLOWS = 0.85;              // sound that follows Nerva's own this closely is Nerva, however loud
const WINDOW = 75;                 // 3 s of slices, to find the delay
const RECENT = 25;                 // 1 s, to say whether the sound follows now
const KNOWN = 12;                  // this many slices with sound teach enough to judge
const RATIOS = 200;
const ENOUGH = 38;                 // 1.5 s whose movement has nothing to do with Nerva's own: somebody talks
const STRANGE = 0.6;
const FIRM = 0.75;
const LOOK_EVERY = 5;              // the delay does not change from one slice to the next

/** How alike two rows of levels move: 1 the same, 0 nothing to do with each other. */
function alike(xs: number[], ys: number[]): number {
  const n = xs.length;
  if (n < 8) return 0;
  let meanX = 0, meanY = 0;
  for (let i = 0; i < n; i++) { meanX += xs[i] / n; meanY += ys[i] / n; }
  let both = 0, squareX = 0, squareY = 0;
  for (let i = 0; i < n; i++) {
    const dx = xs[i] - meanX, dy = ys[i] - meanY;
    both += dx * dy; squareX += dx * dx; squareY += dy * dy;
  }
  return squareX > 1e-9 && squareY > 1e-9 ? both / Math.sqrt(squareX * squareY) : 0;
}

function share(values: number[], part: number): number {
  const ranked = [...values].sort((a, b) => a - b);
  return ranked[Math.min(ranked.length - 1, Math.floor(part * ranked.length))];
}

function keep<T>(row: T[], value: T, most: number): void {
  row.push(value);
  if (row.length > most) row.shift();
}

export type Heard = 'barge' | 'maybe' | '';

/** Fed one slice at a time with `hear`. What it learned of the room stays for the next reply. */
export class BargeDetector {
  private own: Array<[number, number]> = [];            // [when, how loud Nerva played]
  private slices: Array<[number, number[]]> = [];
  private ratios: number[] = [];
  private blind: number[] = [];
  private delay: number | null = null;
  private match = 1;                                    // how well the last seconds follow Nerva's own sound
  private sure = false;                                 // it did follow once: a loud cough does not undo that
  private looked = 0;
  private rings = 0;
  private talk = 0;
  private last: number | null = null;

  /** How long Nerva's sound takes to come back, once known. */
  get delayMs(): number | null { return this.delay === null ? null : this.delay * STEP_MS; }

  /** How loud it comes back, as a share of what is played. */
  get echo(): number | null { return this.ratios.length >= KNOWN ? share(this.ratios, 0.9) : null; }

  /** Nerva stopped speaking: what counts as talk starts again from nothing. */
  rest(): void { this.talk = 0; this.last = null; }

  /** `mic` is the level heard at `now` (milliseconds), `own` what Nerva plays at that moment: 0 for
      silence, null when it plays and nobody knows how loud. 'barge' once somebody has talked long
      enough, 'maybe' while it may be somebody. */
  hear(now: number, mic: number, own: number | null): Heard {
    const passed = this.last === null ? STEP_MS : Math.min(100, Math.max(0, now - this.last));
    this.last = now;
    const [loud, maybe] = own === null ? this.hearBlind(mic) : this.hearBeside(now, mic, own);
    this.talk = loud ? this.talk + passed : Math.max(0, this.talk - passed / 2);
    if (this.talk >= BARGE_MS) { this.talk = 0; return 'barge'; }
    return maybe || this.talk > 0 ? 'maybe' : '';
  }

  private hearBlind(mic: number): [boolean, boolean] {
    if (this.blind.length < RECENT) {                   // the first second only teaches how loud it is here
      this.blind.push(mic);
      return [false, false];
    }
    const bar = Math.min(BLIND_CEILING, Math.max(BLIND_FLOOR, 2 * share(this.blind, 0.9)));
    if (mic <= bar) keep(this.blind, mic, 100);
    return [mic > bar, mic > EARLY * bar];
  }

  private hearBeside(now: number, mic: number, own: number): [boolean, boolean] {
    keep(this.own, [now, own] as [number, number], 64);
    const played = this.played(now);
    keep(this.slices, [mic, played] as [number, number[]], WINDOW);
    this.findDelay();
    const near = this.delay === null ? played : played.slice(Math.max(0, this.delay - 2), this.delay + 3);
    this.rings = Math.max(...near, this.rings * RINGS);
    const quiet = share(this.slices.map(([level]) => level), 0.1);
    const floor = this.slices.length >= 8 ? Math.max(FLOOR, 2.5 * quiet) : FLOOR;
    if (this.rings <= AUDIBLE) return [mic > floor, mic > EARLY * floor];
    const known = this.ratios.length >= KNOWN;
    let bar = known ? Math.max(floor, MARGIN * share(this.ratios, 0.9) * this.rings) : floor;
    let loud: boolean;
    if (this.slices.length >= ENOUGH && this.match < STRANGE && !this.sure) {
      // Taught by a person who talked from Nerva's first word, the echo would look far too loud.
      bar = floor; loud = mic > floor;
    } else if (known) loud = mic > bar && this.follows() < FOLLOWS;
    else loud = mic > bar && this.slices.length >= KNOWN && this.follows() < FOLLOWS / 2;
    if (!loud) keep(this.ratios, mic / this.rings, RATIOS);
    return [loud, loud || (known && mic > EARLY * bar)];
  }

  /** How loud Nerva was at each step back from `now`. */
  private played(now: number): number[] {
    let at = this.own.length - 1;
    const found: number[] = [];
    for (let step = 0; step <= MAX_DELAY_MS / STEP_MS; step++) {
      const then = now - step * STEP_MS;
      while (at > 0 && this.own[at][0] > then + STEP_MS / 2) at--;
      found.push(Math.abs(this.own[at][0] - then) <= 1.5 * STEP_MS ? this.own[at][1] : 0);
    }
    return found;
  }

  private findDelay(): void {
    this.looked++;
    if (this.slices.length < KNOWN || this.looked % LOOK_EVERY) return;
    const heard = this.slices.map(([level]) => level);
    const scores = this.slices[this.slices.length - 1][1].map((_, step) =>
      alike(heard, this.slices.map(([, played]) => played[step])));
    let best = 0;
    scores.forEach((score, step) => { if (score > scores[best]) best = step; });
    if (scores[best] > 0.5 && (this.delay === null || scores[best] > scores[this.delay] + 0.05)) this.delay = best;
    this.match = scores[best];
    this.sure = this.sure || (this.slices.length >= ENOUGH && this.match >= FIRM);
  }

  private follows(): number {
    const recent = this.slices.slice(-RECENT);
    const heard = recent.map(([level]) => level);
    const steps = this.delay === null ? recent[recent.length - 1][1].map((_, step) => step) : [this.delay];
    return Math.max(...steps.map(step => alike(heard, recent.map(([, played]) => played[step]))));
  }
}
