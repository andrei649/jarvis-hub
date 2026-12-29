/* H532 · the short tones of a voice conversation, for somebody who does not look at the screen:
   start (speak now), stop (heard), thinking (still working on the answer), end (it is over).
   The hub plays the same ones for its own microphone (agents/core/voice/tones.py); both are held to
   test/voice-control-cases.json. A browser that may not play sound yet stays silent: a tone that
   comes late would say something that is no longer so. */

export type Cue = 'start' | 'stop' | 'thinking' | 'end';
/** Pitch in Hz and length in milliseconds, one note after the other. */
export const TONES: Record<Cue, [number, number][]> = {
  start: [[660, 70], [880, 90]], stop: [[520, 90]], thinking: [[440, 50]], end: [[660, 80], [440, 130]],
};
const LOUDNESS = 0.12;
const EDGE_S = 0.008;            // a note rises and fades, so that it does not click
const RESUME_MS = 200;           // how long a browser gets to open its sound
const IDLE_MS = 2000;            // the sound device is let go after this

export class VoiceCues {
  private ac: any = null;
  private idle: ReturnType<typeof setTimeout> | null = null;

  /** Play a tone. How many milliseconds from now until it is over, 0 when it is not heard. */
  async play(name: Cue): Promise<number> {
    try {
      const AC = window.AudioContext || (window as any).webkitAudioContext;
      if (!AC) return 0;
      if (!this.ac) this.ac = new AC();
      const ac = this.ac;
      if (typeof ac.createOscillator !== 'function') return 0;
      if (this.idle) { clearTimeout(this.idle); this.idle = null; }
      if (ac.state !== 'running') await Promise.race([Promise.resolve(ac.resume?.()).catch(() => {}), new Promise((late) => setTimeout(late, RESUME_MS))]);
      if (ac.state !== 'running' || ac !== this.ac) return 0;
      let at = ac.currentTime;
      for (const [pitch, ms] of TONES[name]) {
        const note = ac.createOscillator(), loud = ac.createGain(), ends = at + ms / 1000;
        note.frequency.value = pitch;
        loud.gain.setValueAtTime(0, at);
        loud.gain.linearRampToValueAtTime(LOUDNESS, at + EDGE_S);
        loud.gain.setValueAtTime(LOUDNESS, ends - EDGE_S);
        loud.gain.linearRampToValueAtTime(0, ends);
        note.connect(loud); loud.connect(ac.destination);
        note.start(at); note.stop(ends);
        at = ends;
      }
      // Wireless speakers are heard later than the page thinks.
      const late = Math.min(400, 1000 * (Number(ac.outputLatency) || 0));
      const lasts = 1000 * (at - ac.currentTime) + late;
      this.idle = setTimeout(() => { void Promise.resolve(ac.suspend?.()).catch(() => {}); }, lasts + IDLE_MS);
      return lasts;
    } catch { return 0; }
  }

  close() {
    if (this.idle) { clearTimeout(this.idle); this.idle = null; }
    const ac = this.ac; this.ac = null;
    try { void Promise.resolve(ac?.close?.()).catch(() => {}); } catch { /* closed already */ }
  }
}
