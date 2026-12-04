import { afterEach, expect, it } from 'vitest';
import { JSDOM } from 'jsdom';
import { createScene, folderColor } from '../../apps/jarvis-os/public/js/local-map-scene.js';

let dom;
afterEach(() => dom?.window.close());

function harness(onSelect = () => {}, view = { width: 1000, height: 700 }) {
  dom = new JSDOM('<div><canvas></canvas></div>', { pretendToBeVisual: true });
  const { window } = dom;
  const canvas = window.document.querySelector('canvas');
  const drawn = { arcs: [], lines: 0, labels: [], labelPositions: [], backgrounds: [] };
  const context = {
    setTransform() {}, fillRect(x, y, w, h) { drawn.backgrounds.push(this.fillStyle); },
    createRadialGradient() { return { addColorStop() {} }; },
    beginPath() {}, moveTo() {}, lineTo() { drawn.lines++; }, stroke() {},
    arc(x, y, r) { drawn.arcs.push([x, y, r]); }, fill() {},
    measureText(value) { return { width: value.length * 7 }; },
    strokeText() {}, fillText(value, x, y) { drawn.labels.push(value); drawn.labelPositions.push([x, y, value.length * 7]); },
  };
  canvas.getContext = () => context;
  Object.defineProperties(canvas, {
    clientWidth: { value: view.width }, clientHeight: { value: view.height },
    getBoundingClientRect: { value: () => ({ left: 0, top: 0, width: view.width, height: view.height }) },
  });
  let nextFrame = 0;
  const frames = new Map();
  window.requestAnimationFrame = callback => { frames.set(++nextFrame, callback); return nextFrame; };
  window.cancelAnimationFrame = id => frames.delete(id);
  const flush = () => {
    const callbacks = [...frames.values()];
    frames.clear();
    drawn.arcs = [];
    drawn.lines = 0;
    drawn.labels = [];
    drawn.labelPositions = [];
    drawn.backgrounds = [];
    callbacks.forEach(callback => callback());
  };
  const pointer = (type, x, y, extra = {}) => {
    const event = new window.Event(type, { bubbles: true });
    Object.assign(event, { clientX: x, clientY: y, pointerId: 1, button: 0 }, extra);
    canvas.dispatchEvent(event);
  };
  return { canvas, drawn, frames, flush, pointer, scene: createScene(canvas, onSelect) };
}

it('uses stable folder colors and real links for a deterministic 3D layout', () => {
  const h = harness();
  const notes = ['A/One.md', 'A/Two.md', 'B/Three.md'];
  h.scene.setData(notes, [[0, 1], [1, 2]]);
  h.flush();
  const first = h.drawn.arcs.slice(0, 3);
  expect(h.drawn.lines).toBe(2);
  expect(h.drawn.backgrounds).toContain('#060b17');
  expect(folderColor('A/One.md')).toBe(folderColor('A/Other.md'));
  expect(folderColor('A/One.md')).not.toBe(folderColor('B/Three.md'));
  h.scene.setData(notes, [[0, 1], [1, 2]]);
  h.flush();
  expect(h.drawn.arcs.slice(0, 3)).toEqual(first);
  h.scene.destroy();
});

it('picks notes, clears selection, filters picks, and supports camera controls', () => {
  const picks = [];
  const h = harness(index => picks.push(index));
  h.scene.setData(['A/One.md', 'B/Two.md'], [[0, 1]]);
  h.flush();
  const [x, y] = h.drawn.arcs[0];
  h.pointer('pointerdown', x, y);
  h.pointer('pointerup', x, y);
  expect(picks).toEqual([0]);
  h.scene.select(1, true);
  h.scene.setFlat(true);
  h.scene.fit();
  h.flush();
  expect(h.drawn.arcs.length).toBeGreaterThan(2);
  h.scene.filter([0]);
  h.flush();
  expect(h.drawn.arcs).toHaveLength(1);
  h.pointer('pointerdown', 900, 600);
  h.pointer('pointerup', 900, 600);
  expect(picks.at(-1)).toBe(-1);
  h.scene.filter(null);
  h.scene.select(-1);
  h.canvas.dispatchEvent(new dom.window.WheelEvent('wheel', { deltaY: -120, cancelable: true }));
  expect(h.frames.size).toBe(1);
  h.scene.destroy();
  expect(h.frames.size).toBe(0);
});

it('orbits, pans, flattens, and cancels a pointer without choosing a note', () => {
  const picks = [];
  const h = harness(index => picks.push(index));
  h.scene.setData(['A/One.md', 'B/Two.md'], []);
  h.flush();
  const start = h.drawn.arcs[0][0];
  h.pointer('pointerdown', 100, 100);
  h.pointer('pointermove', 150, 120);
  h.pointer('pointerup', 150, 120);
  h.flush();
  expect(h.drawn.arcs[0][0]).not.toBeCloseTo(start);
  const orbitX = h.drawn.arcs[0][0];
  h.pointer('pointerdown', 100, 100, { shiftKey: true });
  h.pointer('pointermove', 130, 100);
  h.pointer('pointerup', 130, 100);
  h.flush();
  expect(h.drawn.arcs[0][0] - orbitX).toBeCloseTo(30);
  h.scene.setFlat(true);
  h.flush();
  const flatX = h.drawn.arcs[0][0];
  h.pointer('pointerdown', 100, 100);
  h.pointer('pointermove', 120, 100);
  h.pointer('pointercancel', 120, 100);
  h.flush();
  expect(h.drawn.arcs[0][0] - flatX).toBeCloseTo(20);
  expect(picks).toEqual([]);
  h.scene.destroy();
});

it('reveals a hovered note name and clears it when the pointer leaves', () => {
  const picks = [];
  const h = harness(index => picks.push(index));
  h.scene.setData(['Main/One.md'], []);
  h.flush();
  const [x, y] = h.drawn.arcs[0];
  h.pointer('pointermove', x, y);
  h.flush();
  expect(h.drawn.labels).toContain('One');
  expect(h.canvas.style.cursor).toBe('pointer');
  h.pointer('pointerleave', x, y);
  h.flush();
  expect(h.drawn.labels).toEqual([]);
  expect(picks).toEqual([]);
  h.scene.destroy();
});

it('keeps the pointed note under the cursor while zooming', () => {
  const h = harness();
  h.scene.setData(['Main/One.md', 'Other/Two.md'], []);
  h.flush();
  const [x, y] = h.drawn.arcs[0];
  h.canvas.dispatchEvent(new dom.window.WheelEvent('wheel', {
    clientX: x, clientY: y, deltaY: -500, cancelable: true,
  }));
  h.flush();
  expect(h.drawn.arcs[0][0]).toBeCloseTo(x);
  expect(h.drawn.arcs[0][1]).toBeCloseTo(y);
  h.scene.destroy();
});

it('fits a skewed constellation and draws every link unless the simplified view is chosen', () => {
  const h = harness(() => {}, { width: 1950, height: 1200 });
  const notes = Array.from({ length: 4000 }, (_, i) =>
    `${i < 3000 ? 'Main' : `Other ${i % 20}`}/Note ${i}.md`);
  const edges = Array.from({ length: 12000 }, (_, i) =>
    [i % notes.length, (i * 17 + 1 + 2 * Math.floor(i / notes.length)) % notes.length]);
  h.scene.setData(notes, edges);
  h.flush();
  expect(h.drawn.arcs).toHaveLength(notes.length);
  expect(h.drawn.lines).toBe(edges.length);
  h.scene.showAllEdges(false);
  h.flush();
  expect(h.drawn.lines).toBeGreaterThan(2000);
  expect(h.drawn.lines).toBeLessThan(4000);
  const x = h.drawn.arcs.map(point => point[0]);
  const y = h.drawn.arcs.map(point => point[1]);
  expect(Math.min(...x)).toBeGreaterThan(350);
  expect(Math.max(...x)).toBeLessThan(1600);
  expect(Math.max(...x) - Math.min(...x)).toBeGreaterThan(900);
  expect(Math.min(...y)).toBeGreaterThan(10);
  expect(Math.max(...y)).toBeLessThan(1120);
  expect(Math.max(...y) - Math.min(...y)).toBeGreaterThan(700);
  expect(Math.max(...h.drawn.arcs.map(point => point[2]))).toBeLessThan(4.3);
  for (let i = 0; i < h.drawn.labelPositions.length; i++) {
    const [x1, y1, w1] = h.drawn.labelPositions[i];
    for (let j = i + 1; j < h.drawn.labelPositions.length; j++) {
      const [x2, y2, w2] = h.drawn.labelPositions[j];
      expect(x1 >= x2 + w2 || x2 >= x1 + w1 || Math.abs(y1 - y2) >= 20).toBe(true);
    }
  }
  h.scene.filter(Array.from({ length: 2876 }, (_, i) => i));
  h.scene.fit();
  h.flush();
  expect(h.drawn.arcs).toHaveLength(2876);
  const mainX = h.drawn.arcs.slice(0, 2876).map(point => point[0]);
  expect(Math.min(...mainX)).toBeGreaterThan(350);
  expect(Math.max(...mainX)).toBeLessThan(1600);
  expect(Math.max(...mainX) - Math.min(...mainX)).toBeGreaterThan(650);
  expect(h.frames.size).toBe(0);
  h.scene.destroy();
});

it('reveals every real incident link when a dense hub is selected', () => {
  const h = harness();
  const notes = Array.from({ length: 4002 }, (_, i) => `Main/Note ${i}.md`);
  const edges = Array.from({ length: 4001 }, (_, i) => [0, i + 1]);
  h.scene.setData(notes, edges);
  h.scene.showAllEdges(false);
  h.flush();
  expect(h.drawn.lines).toBeLessThan(edges.length);
  h.scene.select(0);
  h.flush();
  expect(h.drawn.lines).toBe(edges.length);
  h.scene.destroy();
});

it('draws 3,800 synthetic notes in one idle frame without inventing edges', () => {
  const h = harness();
  const notes = Array.from({ length: 3800 }, (_, i) => `Folder ${i % 40}/Note ${i}.md`);
  const edges = Array.from({ length: 3799 }, (_, i) => [i, i + 1]);
  h.scene.setData(notes, edges);
  expect(h.frames.size).toBe(1);
  h.flush();
  expect(h.drawn.arcs).toHaveLength(3800);
  expect(h.drawn.lines).toBe(3799);
  expect(h.frames.size).toBe(0);
  h.scene.destroy();
});
