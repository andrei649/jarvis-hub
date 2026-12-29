import fs from 'node:fs';
import path from 'node:path';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { JSDOM } from 'jsdom';
import * as THREE from '../../apps/jarvis-os/public/vendor/three/three.module.js';

const appRoot = path.resolve(import.meta.dirname, '../../apps/jarvis-os/public');
let dom, app, exported, downloaded, revoked;

beforeEach(() => {
  dom = new JSDOM(fs.readFileSync(path.join(appRoot, 'index.html'), 'utf8'),
    { runScripts: 'outside-only', url: 'http://localhost:4719' });
  dom.window.HUB = true;
  const source = fs.readFileSync(path.join(appRoot, 'js/main.js'), 'utf8')
    .replace(/^import .*;\r?\n/gm, '')
    .replaceAll('await import("./workshop-export.js")', 'await window.importWorkshopExport()')
    .replace(/window.addEventListener\("DOMContentLoaded",[\s\S]*$/, 'window.App = JarvisOSApp;');
  dom.window.eval(source);
  app = Object.create(dom.window.App.prototype);
  app.activeView = 'robot';
  app.robotWorkshop = { robotRoot: { name: 'Robot' }, explodeTarget: 0, capturePNG: () => 'data:image/png;base64,AA==' };
  app.houseWorkshop = { houseRoot: { name: 'House' }, miniatureEnvGroup: { name: 'Diorama' }, viewMode: '3d', capturePNG: () => 'data:image/png;base64,AA==' };
  app.hud = { showSubtitle: vi.fn() };
  exported = [];
  downloaded = [];
  revoked = [];
  dom.window.URL.createObjectURL = () => 'blob:workshop';
  dom.window.URL.revokeObjectURL = url => revoked.push(url);
  dom.window.HTMLAnchorElement.prototype.click = function () { downloaded.push([this.download, this.href]); };
  dom.window.importWorkshopExport = async () => ({ workshopGLB: async roots => {
    exported.push(roots);
    return new dom.window.Blob(['glb']);
  }, houseFloorPlanSVG: () => '<svg xmlns="http://www.w3.org/2000/svg"/>' });
});

afterEach(() => dom.window.close());

it('exports only the active model, including the visible miniature diorama', async () => {
  app._renderRobotTopBar();
  expect(await app.exportWorkshopModel()).toBe(true);
  expect(exported[0]).toEqual([app.robotWorkshop.robotRoot]);
  expect(downloaded[0][0]).toBe('jarvis-reactor-companion.glb');
  app.activeView = 'house';
  app.houseWorkshop.viewMode = 'miniature';
  app._renderHouseTopBar();
  expect(await app.exportWorkshopModel()).toBe(true);
  expect(exported[1]).toEqual([app.houseWorkshop.houseRoot, app.houseWorkshop.miniatureEnvGroup]);
  expect(downloaded[1][0]).toBe('pool-home-miniature.glb');
  expect(dom.window.document.getElementById('hs-save-btn')).not.toBeNull();
  await new Promise(resolve => setTimeout(resolve, 0));
  expect(revoked).toEqual(['blob:workshop', 'blob:workshop']);
});

it('rejects duplicate requests and drops a completed export after leaving the view', async () => {
  let finish;
  dom.window.importWorkshopExport = async () => ({ workshopGLB: () => new Promise(resolve => { finish = resolve; }) });
  app._renderRobotTopBar();
  const first = app.exportWorkshopModel();
  expect(await app.exportWorkshopModel()).toBe(false);
  await Promise.resolve();
  expect(dom.window.document.getElementById('rb-export-btn').disabled).toBe(true);
  expect(dom.window.document.getElementById('workshop-export-status').textContent).toMatch(/Exporting/);
  app._cancelWorkshopExport();
  app.activeView = 'galaxy';
  finish(new dom.window.Blob(['glb']));
  expect(await first).toBe(false);
  expect(downloaded).toHaveLength(0);
  expect(dom.window.document.getElementById('rb-export-btn').disabled).toBe(false);
});

it('reports failures, allows retry, and never downloads outside a workshop', async () => {
  app.activeView = 'computer';
  expect(await app.exportWorkshopModel()).toBe(false);
  expect(downloaded).toHaveLength(0);
  app.activeView = 'house';
  app._renderHouseTopBar();
  dom.window.importWorkshopExport = async () => ({ workshopGLB: async () => { throw new Error('synthetic failure'); } });
  expect(await app.exportWorkshopModel()).toBe(false);
  expect(dom.window.document.getElementById('workshop-export-status').textContent).toMatch(/Could not export/);
  expect(dom.window.document.getElementById('hs-export-btn').disabled).toBe(false);
  dom.window.importWorkshopExport = async () => ({ workshopGLB: async roots => {
    exported.push(roots);
    return new dom.window.Blob(['glb']);
  } });
  expect(await app.exportWorkshopModel()).toBe(true);
  expect(downloaded).toHaveLength(1);
});

it('downloads the house floor plan only from the house workshop', async () => {
  expect(await app.exportHouseFloorPlan()).toBe(false);
  app.activeView = 'house';
  app._renderHouseTopBar();
  expect(dom.window.document.getElementById('hs-svg-btn').textContent).toMatch(/Illustrator/);
  expect(await app.exportHouseFloorPlan()).toBe(true);
  expect(downloaded[0][0]).toBe('pool-home-floor-plan.svg');
  expect(dom.window.document.getElementById('workshop-export-status').textContent).toMatch(/Downloaded/);
});

it('cancels a pending floor plan export when the house view is left', async () => {
  let release;
  app.activeView = 'house';
  app._renderHouseTopBar();
  dom.window.importWorkshopExport = () => new Promise(resolve => { release = resolve; });
  const pending = app.exportHouseFloorPlan();
  expect(await app.exportHouseFloorPlan()).toBe(false);
  expect(dom.window.document.getElementById('hs-svg-btn').disabled).toBe(true);
  expect(dom.window.document.getElementById('hs-export-btn').disabled).toBe(true);
  expect(dom.window.document.getElementById('workshop-export-status').textContent).toMatch(/Exporting floor plan/);
  app._cancelWorkshopExport();
  app.activeView = 'galaxy';
  release({ houseFloorPlanSVG: () => '<svg/>' });
  expect(await pending).toBe(false);
  expect(downloaded).toHaveLength(0);
});

it('keeps a prompt draft and seeds an empty Hub prompt for model edits', () => {
  app._renderRobotTopBar();
  const input = dom.window.document.getElementById('jarvis-prompt-input');
  dom.window.document.getElementById('rb-ai-edit-btn').click();
  expect(input.value).toBe('Edit model: ');
  expect(dom.window.document.activeElement).toBe(input);
  input.value = 'my draft';
  dom.window.document.getElementById('rb-ai-edit-btn').click();
  expect(input.value).toBe('Edit model: my draft');
  dom.window.document.getElementById('rb-ai-edit-btn').click();
  expect(input.value).toBe('Edit model: my draft');
});

it('loads an uploaded plan only as a reference beside the example model', () => {
  const title = dom.window.document.getElementById('workshop-title').textContent;
  const opened = vi.fn();
  app.openHouseWorkshop = opened;
  app.hud.speak = vi.fn();
  dom.window.FileReader = class {
    readAsDataURL() { this.result = 'data:image/png;base64,AA=='; this.onload(); }
  };
  app._loadCustomFloorplanFile({ name: 'my-house.png' });
  expect(opened).toHaveBeenCalledWith(false);
  expect(dom.window.document.getElementById('your-picture-img').src).toContain('data:image/png');
  expect(dom.window.document.getElementById('workshop-title').textContent).toBe(title);
  expect(app.hud.speak.mock.calls[0][0]).toMatch(/reference image.*example model/i);
});

it('applies every hex housing color exactly while retaining named preset colors', () => {
  const source = fs.readFileSync(path.join(appRoot, 'js/workshop-robot.js'), 'utf8')
    .replace(/^import .*;\r?\n/gm, '')
    .replace('export class RobotWorkshop', 'class RobotWorkshop');
  dom.window.eval(`${source}\nwindow.RobotWorkshop = RobotWorkshop;`);
  const robot = Object.create(dom.window.RobotWorkshop.prototype);
  const colors = [];
  robot.housingMat = { color: { set: color => colors.push(color) } };
  robot.housingPartEntry = { label: '', group: {} };
  robot.applyMaterialEdit({ housingColor: '#c81e2b' });
  expect(colors.at(-1)).toBe('#c81e2b');
  expect(robot.housingPartEntry.group.name).toContain('#c81e2b');
  expect(robot.housingMat.name).toContain('#c81e2b');
  robot.applyMaterialEdit({ housingColor: 'red' });
  expect(colors.at(-1)).toBe('#b91c1c');
  robot.applyMaterialEdit({ housingColor: 'silver' });
  expect(colors.at(-1)).toBe('#d8dee9');
});

it('opens only known workshop deep links without a staged build', () => {
  const source = fs.readFileSync(path.join(appRoot, 'js/main.js'), 'utf8');
  const boot = source.slice(source.lastIndexOf('window.addEventListener("DOMContentLoaded"'))
    .replace('window.addEventListener("DOMContentLoaded", () => {', '(() => {')
    .replace('new JarvisOSApp()', 'window.fakeApp')
    .replace(/\}\);\s*$/, '})();');
  const opened = [];
  dom.window.fakeApp = {
    openRobotWorkshop: animate => opened.push(['robot', animate]),
    openHouseWorkshop: animate => opened.push(['house', animate]),
  };
  for (const studio of ['robot', 'house', 'other']) {
    dom.window.history.replaceState({}, '', `/?studio=${studio}`);
    dom.window.eval(boot);
  }
  expect(opened).toEqual([['robot', false], ['house', false]]);
});

it('measures requested house room extensions in actual scene meters', () => {
  dom.window.THREE = THREE;
  dom.window.HTMLCanvasElement.prototype.getContext = () => ({
    fillRect() {}, beginPath() {}, moveTo() {}, lineTo() {}, stroke() {}, arc() {},
  });
  const source = fs.readFileSync(path.join(appRoot, 'js/workshop-house.js'), 'utf8')
    .replace(/^import .*;\r?\n/gm, '')
    .replace('export class HouseWorkshop', 'class HouseWorkshop');
  dom.window.eval(`${source}\nwindow.HouseWorkshop = HouseWorkshop;`);
  const house = Object.create(dom.window.HouseWorkshop.prototype);
  house.houseRoot = new THREE.Group();
  house.miniatureEnvGroup = new THREE.Group();
  house.hemiLight = new THREE.HemisphereLight();
  house.sunLight = new THREE.DirectionalLight();
  house.renderer = { toneMappingExposure: 1 };
  house.scene = { background: null };
  house.viewMode = '3d';
  house.state = { livingRoomExtraMeters: 0, kitchenExtraMeters: 0,
    showRoof: false, centeredDoorNoStairs: false, garageCars: false,
    poolBackPalmsAndFlowers: false, poolLoungeChairs: false, explodedLayers: false };
  const size = () => house.houseRoot.getObjectByName('Interior tiled floor').geometry.parameters;
  house._rebuildArchitecture();
  const initial = size();
  const exportSource = fs.readFileSync(path.join(appRoot, 'js/workshop-export.js'), 'utf8')
    .replace(/^import .*;\r?\n/gm, '')
    .replace('export async function workshopGLB', 'async function workshopGLB')
    .replace('export function houseFloorPlanSVG', 'function houseFloorPlanSVG')
    .replace('export function houseFloorPlanIllustratorScript', 'function houseFloorPlanIllustratorScript');
  dom.window.eval(`${exportSource}\nwindow.houseFloorPlanSVG = houseFloorPlanSVG; window.houseFloorPlanIllustratorScript = houseFloorPlanIllustratorScript;`);
  const plan = () => new dom.window.DOMParser().parseFromString(dom.window.houseFloorPlanSVG(house), 'image/svg+xml');
  const originalPlan = plan();
  const originalFloor = originalPlan.querySelector('#floors rect');
  expect(originalPlan.querySelectorAll('#walls rect').length).toBeGreaterThan(10);
  expect(originalPlan.querySelectorAll('#pools rect')).toHaveLength(2);
  expect(originalPlan.documentElement.getAttribute('width')).toMatch(/mm$/);
  expect(originalPlan.querySelector('#labels').textContent).toContain('Great Room');
  expect(originalPlan.querySelector('#scale').hasAttribute('stroke')).toBe(false);
  expect(originalPlan.querySelector('#scale path').getAttribute('stroke')).toBe('#0f172a');
  const originalScript = dom.window.houseFloorPlanIllustratorScript(house);
  const scriptData = (source) => JSON.parse(source.match(/var data = (.*);/)[1]);
  const originalData = scriptData(originalScript);
  expect(originalData.groups.map((group) => group[0])).toEqual(['Floors', 'Garage', 'Deck', 'Pools', 'Walls']);
  expect(originalData.groups.reduce((count, group) => count + group[1].length, 0))
    .toBe(originalPlan.querySelectorAll('rect').length);
  expect(originalData.labels.map((label) => label[0])).toEqual([...originalPlan.querySelectorAll('#labels text')].map((node) => node.textContent));
  expect(originalData.scaleLabels.map((label) => label[0])).toEqual(['0', '5 m · 1:100']);
  expect(originalData.width * 25.4 / 72).toBeCloseTo(parseFloat(originalPlan.documentElement.getAttribute('width')));
  expect(originalData.height * 25.4 / 72).toBeCloseTo(parseFloat(originalPlan.documentElement.getAttribute('height')));
  expect(() => new dom.window.Function(originalScript)).not.toThrow();
  expect(originalScript).toContain('group.textFrames.pointText([item[1], item[2]])');
  expect(originalScript).toContain('addText(rooms, data.labels[k], true)');
  expect(originalScript).toContain('addText(scale, data.scaleLabels[s], false)');
  expect(originalScript).toContain('centered ? Justification.CENTER : Justification.LEFT');
  expect(originalData.scaleLabels.every((item) => item[2] > 0 && item[2] < originalData.height)).toBe(true);
  expect(originalScript).toContain('draft.close(SaveOptions.DONOTSAVECHANGES)');
  const roomLabels = house.roomLabels;
  house.roomLabels = () => [{ name: 'x)\nshowpage\n(é', x: 0, z: 0 }];
  const injected = dom.window.houseFloorPlanIllustratorScript(house);
  expect(scriptData(injected).labels[0][0]).toBe('x)\nshowpage\n(é');
  expect(() => new dom.window.Function(injected)).not.toThrow();
  house.roomLabels = () => [{ name: 'bad', x: Infinity, z: 0 }];
  expect(() => dom.window.houseFloorPlanIllustratorScript(house)).toThrow(/floor plan exceeds Illustrator canvas/);
  house.roomLabels = roomLabels;
  const oldFloor = house.houseRoot.getObjectByName('Interior tiled floor');
  const oldWater = house.waterTex;
  const envMesh = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), new THREE.MeshBasicMaterial());
  house.miniatureEnvGroup.add(envMesh);
  oldFloor.geometry.dispose = vi.fn();
  oldFloor.material.dispose = vi.fn();
  oldFloor.material.map.dispose = vi.fn();
  oldWater.dispose = vi.fn();
  envMesh.geometry.dispose = vi.fn();
  envMesh.material.dispose = vi.fn();
  house.state.kitchenExtraMeters = 1.25;
  house.state.livingRoomExtraMeters = 2;
  house._rebuildArchitecture();
  const changedPlan = plan();
  const changedScript = dom.window.houseFloorPlanIllustratorScript(house);
  const changedFloor = changedPlan.querySelector('#floors rect');
  expect(Number(changedFloor.getAttribute('width')) - Number(originalFloor.getAttribute('width'))).toBeCloseTo(1.25);
  expect(Number(changedFloor.getAttribute('height')) - Number(originalFloor.getAttribute('height'))).toBeCloseTo(2);
  expect(scriptData(changedScript).width * 25.4 / 72)
    .toBeCloseTo(parseFloat(changedPlan.documentElement.getAttribute('width')));
  expect(changedPlan.querySelector('#labels').textContent).toContain('Kitchen & Dining');
  expect(oldFloor.geometry.dispose).toHaveBeenCalledOnce();
  expect(oldFloor.material.dispose).toHaveBeenCalledOnce();
  expect(oldFloor.material.map.dispose).toHaveBeenCalledOnce();
  expect(oldWater.dispose).toHaveBeenCalledOnce();
  expect(envMesh.geometry.dispose).not.toHaveBeenCalled();
  expect(envMesh.material.dispose).not.toHaveBeenCalled();
  expect(size().width - initial.width).toBeCloseTo(1.25);
  expect(size().depth - initial.depth).toBeCloseTo(2);
  expect(house.houseRoot.scale.x).toBe(1);
  house.viewMode = 'miniature';
  house._rebuildArchitecture();
  expect(size().width - initial.width).toBeCloseTo(1.25);
  expect(size().depth - initial.depth).toBeCloseTo(2);
});

it('honors absolute roof visibility during exploded edits and reports a no-op', () => {
  dom.window.THREE = THREE;
  dom.window.HTMLCanvasElement.prototype.getContext = () => ({
    fillRect() {}, beginPath() {}, moveTo() {}, lineTo() {}, stroke() {}, arc() {},
  });
  const source = fs.readFileSync(path.join(appRoot, 'js/workshop-house.js'), 'utf8')
    .replace(/^import .*;\r?\n/gm, '')
    .replace('export class HouseWorkshop', 'class HouseWorkshop');
  dom.window.eval(`${source}\nwindow.HouseWorkshop = HouseWorkshop;`);
  const house = Object.create(dom.window.HouseWorkshop.prototype);
  house.houseRoot = new THREE.Group();
  house.miniatureEnvGroup = new THREE.Group();
  house.hemiLight = new THREE.HemisphereLight();
  house.sunLight = new THREE.DirectionalLight();
  house.renderer = { toneMappingExposure: 1 };
  house.scene = { background: null };
  house.viewMode = '3d';
  house.state = { livingRoomExtraMeters: 0, kitchenExtraMeters: 0,
    showRoof: false, roofVisibilityOverride: null, centeredDoorNoStairs: false,
    garageCars: false, poolBackPalmsAndFlowers: false,
    poolLoungeChairs: false, explodedLayers: false };
  house._rebuildArchitecture();
  house.applyEdit({ explodedHouse: true, showRoof: false });
  expect(house.stepGroups.roof.visible).toBe(false);
  house.applyEdit({ showRoof: true });
  expect(house.stepGroups.roof.visible).toBe(true);
  let noChange;
  house.applyEdit({ showRoof: true }, steps => { noChange = steps; });
  expect(noChange).toEqual([]);
  house.applyEdit({ explodedHouse: false, showRoof: false });
  expect(house.stepGroups.roof.visible).toBe(false);
});

it('moves the room labels with an enlarged room on screen, in the SVG and in the Illustrator script', async () => {
  dom.window.THREE = THREE;
  dom.window.HTMLCanvasElement.prototype.getContext = () => ({
    fillRect() {}, beginPath() {}, moveTo() {}, lineTo() {}, stroke() {}, arc() {},
  });
  const load = (file, exports) => dom.window.eval(
    `${fs.readFileSync(path.join(appRoot, 'js', file), 'utf8').replace(/^import .*;\r?\n/gm, '').replace(/^export /gm, '')}
    Object.assign(window, { ${exports} });`);
  load('workshop-house.js', 'HouseWorkshop');
  load('workshop-export.js', 'houseFloorPlanSVG, houseFloorPlanIllustratorScript');
  const document = dom.window.document;
  // The real workshop without WebGL: only the renderer and the orbit controls are stand-ins.
  const house = Object.create(dom.window.HouseWorkshop.prototype);
  Object.assign(house, {
    active: true, phase: 0, viewMode: '3d', scene: { background: null },
    houseRoot: new THREE.Group(), miniatureEnvGroup: new THREE.Group(),
    hemiLight: new THREE.HemisphereLight(), sunLight: new THREE.DirectionalLight(),
    calloutSvg: document.getElementById('exploded-svg'), calloutLabelsEl: document.getElementById('exploded-labels'),
    camera: new THREE.PerspectiveCamera(38, dom.window.innerWidth / dom.window.innerHeight, 0.2, 240),
    controls: { target: new THREE.Vector3(0.2, 0.2, 0.2), update() {} },
    state: { livingRoomExtraMeters: 0, kitchenExtraMeters: 0, showRoof: false, roofVisibilityOverride: null,
      showRoomLabels: false, centeredDoorNoStairs: false, garageCars: false,
      poolBackPalmsAndFlowers: false, poolLoungeChairs: false, explodedLayers: false },
  });
  house.renderer = { toneMappingExposure: 1, render: () => house.camera.updateMatrixWorld() };
  app.activeView = 'house';
  app.houseWorkshop = house;
  app.hud.setStatus = vi.fn();
  app._showBuildChecklist = vi.fn();
  dom.window.importWorkshopExport = async () => dom.window;
  let blob;
  dom.window.URL.createObjectURL = made => { blob = made; return 'blob:workshop'; };
  const read = made => new Promise(resolve => {
    const reader = new dom.window.FileReader();
    reader.onload = () => resolve(reader.result);
    reader.readAsText(made);
  });

  /* Where the two labels are, in metres, on each of the three surfaces a person sees. The camera is
     put back to one place first, so only the room can move a label on screen. */
  const surfaces = async () => {
    house.cameraGoal = null;
    house.camera.position.set(0, 22.5, 16.2);
    house.camera.lookAt(house.controls.target);
    house.tick(0.016);
    const screen = Object.fromEntries([...document.querySelectorAll('#exploded-labels .exploded-pill')]
      .map(pill => [pill.textContent, [parseFloat(pill.style.left), parseFloat(pill.style.top)]]));
    expect(await app.exportHouseFloorPlan()).toBe(true);
    const plan = new dom.window.DOMParser().parseFromString(await read(blob), 'image/svg+xml');
    const num = (node, name) => Number(node.getAttribute(name));
    const svg = Object.fromEntries([...plan.querySelectorAll('#labels text')]
      .map(text => [text.textContent, [num(text, 'x'), num(text, 'y')]]));
    const walls = [...plan.querySelectorAll('#walls rect')]
      .map(r => ({ x: num(r, 'x'), z: num(r, 'y'), w: num(r, 'width'), d: num(r, 'height') }));
    expect(await app.exportWorkshopModel('jsx')).toBe(true);
    const data = JSON.parse((await read(blob)).match(/var data = (.*);/)[1]);
    const metre = 72 / 25.4 * 10;
    const [floorX, floorTop] = data.groups[0][1][0];
    const script = Object.fromEntries(data.labels
      .map(([name, x, y]) => [name, [(x - floorX) / metre, (floorTop - y) / metre]]));
    return { screen, svg, walls, script };
  };
  // The first wall a person meets walking east or south from the label, and the one to the north.
  const east = (walls, [x, z]) => Math.min(...walls.filter(w => w.x > x && w.z <= z && z <= w.z + w.d).map(w => w.x));
  const south = (walls, [x, z]) => Math.min(...walls.filter(w => w.z > z && w.x <= x && x <= w.x + w.w).map(w => w.z));
  const north = (walls, [x, z]) => Math.max(...walls.filter(w => w.z + w.d < z && w.x <= x && x <= w.x + w.w).map(w => w.z + w.d));

  house._rebuildArchitecture();
  house.tick(0.016);
  expect(document.getElementById('exploded-callout-layer').classList.contains('hidden')).toBe(true);
  app.editHouse({ showLabels: true });
  const before = await surfaces();
  expect(document.getElementById('exploded-callout-layer').classList.contains('hidden')).toBe(false);
  expect(Object.keys(before.screen)).toEqual(Object.keys(before.svg));

  app.editHouse({ enlargeKitchen: 1.25 });
  const wider = await surfaces();
  app.editHouse({ enlargeLivingRoom: 2 });
  const after = await surfaces();

  const kitchen = 'Kitchen & Dining', great = 'Great Room';
  const moved = (a, b, name) => [b[name][0] - a[name][0], b[name][1] - a[name][1]];
  for (const surface of ['svg', 'script']) {
    const [kx, kz] = moved(before[surface], wider[surface], kitchen);
    expect(kx).toBeCloseTo(0.625, 2);
    expect(kz).toBeCloseTo(0, 2);
    const [gx, gz] = moved(wider[surface], after[surface], great);
    expect(gx).toBeCloseTo(0, 2);
    expect(gz).toBeCloseTo(1, 2);
    // Only the enlarged room's label moves.
    for (const name of Object.keys(before.svg)) {
      const still = [...(name === kitchen ? [] : moved(before[surface], wider[surface], name)),
        ...(name === great ? [] : moved(wider[surface], after[surface], name))];
      for (const shift of still) expect(shift, `${surface} ${name}`).toBeCloseTo(0, 3);
    }
  }
  // The walls moved by the whole extension and each label is still inside its room.
  expect(east(after.walls, after.svg[kitchen]) - east(before.walls, before.svg[kitchen])).toBeCloseTo(1.25);
  expect(south(after.walls, after.svg[great]) - south(before.walls, before.svg[great])).toBeCloseTo(2);
  for (const name of [kitchen, great]) {
    for (const wall of [east, south, north]) expect(Number.isFinite(wall(after.walls, after.svg[name]))).toBe(true);
  }
  // On screen east is right and south is down, by exactly the projection of the moved room centre.
  expect(wider.screen[kitchen][0]).toBeGreaterThan(before.screen[kitchen][0] + 5);
  expect(after.screen[great][1]).toBeGreaterThan(wider.screen[great][1] + 5);
  expect(wider.screen[great]).toEqual(before.screen[great]);
  for (const { screen, svg } of [before, wider, after]) {
    for (const [name, y] of [[kitchen, 1.4], [great, 1.4]]) {
      const at = new THREE.Vector3(svg[name][0], y, svg[name][1]).project(house.camera);
      expect(screen[name][0]).toBeCloseTo((at.x * 0.5 + 0.5) * dom.window.innerWidth, 0);
      expect(screen[name][1]).toBeCloseTo((0.5 - at.y * 0.5) * dom.window.innerHeight, 0);
    }
  }
});
