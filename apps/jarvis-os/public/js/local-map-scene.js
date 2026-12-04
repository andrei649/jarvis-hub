const BACKGROUND = '#060b17';
const TAU = Math.PI * 2;

function hash(value) {
  let result = 2166136261;
  for (let i = 0; i < value.length; i++) result = Math.imul(result ^ value.charCodeAt(i), 16777619);
  return result >>> 0;
}

function folder(path) {
  return path.includes('/') ? path.slice(0, path.indexOf('/')) : '(root)';
}

export function folderColor(path) {
  return `hsl(${hash(folder(path)) % 360} 82% 69%)`;
}

function unit(seed) {
  return hash(seed) / 4294967296;
}

export function createScene(canvas, onSelect) {
  const win = canvas.ownerDocument.defaultView;
  const ctx = canvas.getContext('2d');
  if (!ctx) throw new Error('Galaxy needs a 2D canvas');
  canvas.style.width = '100%';
  canvas.style.height = '100%';
  canvas.style.touchAction = 'none';

  let notes = [], edges = [], positions = new Float32Array(0), degrees = new Uint32Array(0);
  let colors = [], labels = [], roots = [], hubs = [], neighbors = [];
  let matched = null, selected = -1, hovered = -1, flat = false, yaw = 0.38, pitch = -0.22;
  let zoom = 1, fitScale = 0, fullFitScale = 0, panX = 0, panY = 0, width = 1, height = 1, pixelRatio = 1;
  let autoFit = true, allEdges = true, drawnEdges = [], clusters = [];
  let frame = 0, destroyed = false, pointer = null;
  let screenX = new Float32Array(0), screenY = new Float32Array(0), size = new Float32Array(0);
  const starSeeds = Array.from({ length: 90 }, (_, i) => [unit(`star-x-${i}`), unit(`star-y-${i}`), unit(`star-a-${i}`)]);

  function resize() {
    const rect = canvas.getBoundingClientRect();
    const nextWidth = Math.max(1, canvas.clientWidth || rect.width || canvas.parentElement?.clientWidth || 1);
    const nextHeight = Math.max(1, canvas.clientHeight || rect.height || canvas.parentElement?.clientHeight || 1);
    const nextRatio = Math.min(win.devicePixelRatio || 1, 2);
    if (width === nextWidth && height === nextHeight && pixelRatio === nextRatio && canvas.width) return;
    width = nextWidth;
    height = nextHeight;
    pixelRatio = nextRatio;
    canvas.width = Math.round(width * pixelRatio);
    canvas.height = Math.round(height * pixelRatio);
    if (autoFit && notes.length) fit();
    else invalidate();
  }

  function invalidate() {
    if (!destroyed && !frame) frame = win.requestAnimationFrame(draw);
  }

  function project() {
    const angleY = flat ? 0 : yaw, angleX = flat ? 0 : pitch;
    const cy = Math.cos(angleY), sy = Math.sin(angleY), cx = Math.cos(angleX), sx = Math.sin(angleX);
    const scale = fitScale * zoom;
    for (let i = 0; i < notes.length; i++) {
      const p = i * 3, x = positions[p], y = positions[p + 1], z = flat ? 0 : positions[p + 2];
      const rx = x * cy + z * sy, rz = z * cy - x * sy;
      const ry = y * cx - rz * sx, depth = y * sx + rz * cx;
      const perspective = flat ? 1 : 1 / Math.max(0.55, 1 + depth * 0.38);
      screenX[i] = width / 2 + panX + rx * scale * perspective;
      screenY[i] = height / 2 + panY + ry * scale * perspective;
      size[i] = Math.min(4.2, 1.25 + Math.sqrt(degrees[i]) * 0.24 + Math.log2(Math.max(1, zoom)) * 0.35)
        * Math.max(0.75, Math.min(1.3, perspective));
    }
  }

  function draw() {
    frame = 0;
    if (destroyed) return;
    resize();
    ctx.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0);
    ctx.fillStyle = BACKGROUND;
    ctx.fillRect(0, 0, width, height);

    const glow = ctx.createRadialGradient(width * 0.5, height * 0.48, 0, width * 0.5, height * 0.48, Math.max(width, height) * 0.65);
    glow.addColorStop(0, '#14243d');
    glow.addColorStop(1, BACKGROUND);
    ctx.fillStyle = glow;
    ctx.fillRect(0, 0, width, height);
    ctx.fillStyle = '#d4e7ff';
    for (const [x, y, alpha] of starSeeds) {
      ctx.globalAlpha = 0.08 + alpha * 0.22;
      ctx.fillRect(x * width, y * height, 1, 1);
    }
    ctx.globalAlpha = 1;
    if (!notes.length) return;
    project();

    for (const indices of clusters.slice(0, 8)) {
      const visible = matched ? indices.filter(i => matched.has(i)) : indices;
      if (!visible.length) continue;
      let x = 0, y = 0, radius = 0;
      for (const i of visible) { x += screenX[i]; y += screenY[i]; }
      x /= visible.length; y /= visible.length;
      for (const i of visible) radius = Math.max(radius, Math.hypot(screenX[i] - x, screenY[i] - y));
      radius = Math.max(35, radius * 1.25);
      const nebula = ctx.createRadialGradient(x, y, 0, x, y, radius);
      nebula.addColorStop(0, colors[visible[0]]);
      nebula.addColorStop(1, 'rgba(6,11,23,0)');
      ctx.globalAlpha = 0.1;
      ctx.fillStyle = nebula;
      ctx.fillRect(x - radius, y - radius, radius * 2, radius * 2);
    }
    ctx.globalAlpha = 1;

    const focusIndex = selected >= 0 && (!matched || matched.has(selected)) ? selected : hovered;
    ctx.lineWidth = 0.55;
    ctx.strokeStyle = '#69a5cf';
    ctx.globalAlpha = focusIndex < 0 ? (edges.length > 4000 ? 0.12 : 0.2) : 0.045;
    ctx.beginPath();
    for (const [a, b] of allEdges || matched?.size < 500 ? edges : drawnEdges) {
      if (matched && (!matched.has(a) || !matched.has(b))) continue;
      if (focusIndex >= 0 && (a === focusIndex || b === focusIndex)) continue;
      ctx.moveTo(screenX[a], screenY[a]);
      ctx.lineTo(screenX[b], screenY[b]);
    }
    ctx.stroke();
    if (focusIndex >= 0) {
      ctx.beginPath();
      ctx.strokeStyle = colors[focusIndex];
      ctx.lineWidth = 1.1;
      ctx.globalAlpha = 0.62;
      for (const [a, b] of edges) {
        if (a !== focusIndex && b !== focusIndex) continue;
        if (matched && (!matched.has(a) || !matched.has(b))) continue;
        ctx.moveTo(screenX[a], screenY[a]);
        ctx.lineTo(screenX[b], screenY[b]);
      }
      ctx.stroke();
    }
    ctx.globalAlpha = 1;

    for (let i = 0; i < notes.length; i++) {
      if (matched && !matched.has(i)) continue;
      const active = i === focusIndex || (focusIndex >= 0 && neighbors[focusIndex]?.has(i));
      ctx.globalAlpha = focusIndex >= 0 && !active ? 0.28 : 0.92;
      ctx.fillStyle = colors[i];
      ctx.beginPath();
      ctx.arc(screenX[i], screenY[i], size[i] + (active ? 0.5 : 0), 0, TAU);
      ctx.fill();
      if (i === focusIndex) {
        ctx.globalAlpha = 0.85;
        ctx.strokeStyle = '#ffffff';
        ctx.lineWidth = 1.4;
        ctx.beginPath();
        ctx.arc(screenX[i], screenY[i], size[i] + 5, 0, TAU);
        ctx.stroke();
      }
    }
    ctx.globalAlpha = 1;
    ctx.font = '600 12px system-ui, sans-serif';
    ctx.textBaseline = 'middle';
    const occupied = [];
    const labelIndices = [...new Set([hovered, selected, ...hubs.slice(0, zoom > 2 ? 14 : 6)])];
    for (const i of labelIndices) {
      if (i < 0) continue;
      if (matched && !matched.has(i) && i !== selected) continue;
      if (focusIndex >= 0 && i !== selected && i !== hovered && !neighbors[focusIndex]?.has(i)) continue;
      const label = labels[i];
      const labelWidth = Math.min(300, ctx.measureText(label).width);
      let x = screenX[i] + size[i] + 9;
      if (x + labelWidth + 12 > width - 12) x = screenX[i] - size[i] - labelWidth - 14;
      x = Math.max(12, Math.min(x, width - labelWidth - 12));
      const y = Math.max(16, Math.min(screenY[i], height - 16));
      if (occupied.some(([ox, oy, ow]) => x < ox + ow + 9 && x + labelWidth + 9 > ox && Math.abs(y - oy) < 20)) continue;
      occupied.push([x, y, labelWidth]);
      ctx.fillStyle = '#07111fe8';
      ctx.fillRect(x - 5, y - 10, labelWidth + 10, 20);
      ctx.fillStyle = '#f2f7ff';
      ctx.fillText(label, x, y, 300);
    }
  }

  function setData(nextNotes, nextEdges) {
    notes = Array.isArray(nextNotes) ? nextNotes.slice() : [];
    roots = notes.map(folder);
    colors = notes.map(folderColor);
    labels = notes.map(path => path.slice(path.lastIndexOf('/') + 1).replace(/\.md$/i, ''));
    edges = [];
    degrees = new Uint32Array(notes.length);
    neighbors = Array.from({ length: notes.length }, () => new Set());
    for (const edge of nextEdges || []) {
      const [a, b] = edge;
      if (!Number.isInteger(a) || !Number.isInteger(b) || a < 0 || b < 0 || a >= notes.length || b >= notes.length || a === b) continue;
      edges.push([a, b]);
      degrees[a]++;
      degrees[b]++;
      neighbors[a].add(b);
      neighbors[b].add(a);
    }
    drawnEdges = edges.length > 4000 ? edges.filter((_, i) => i % Math.ceil(edges.length / 3000) === 0) : edges;
    const groups = new Map();
    for (let i = 0; i < notes.length; i++) {
      if (!groups.has(roots[i])) groups.set(roots[i], []);
      groups.get(roots[i]).push(i);
    }
    const names = [...groups.keys()].sort((a, b) => groups.get(b).length - groups.get(a).length || a.localeCompare(b));
    clusters = names.map(name => groups.get(name));
    const anchors = new Map(), placed = [], spatial = new Map();
    const cell = 0.15;
    const cells = (x, y, radius, visit) => {
      for (let gx = Math.floor((x - radius) / cell); gx <= Math.floor((x + radius) / cell); gx++) {
        for (let gy = Math.floor((y - radius) / cell); gy <= Math.floor((y + radius) / cell); gy++) visit(`${gx},${gy}`);
      }
    };
    let nextStep = 1;
    for (const name of names) {
      const radius = Math.max(0.055, Math.sqrt(groups.get(name).length / Math.max(notes.length, 1)) * 0.73);
      let x = 0, y = 0;
      if (placed.length) {
        for (let step = nextStep; ; step++) {
          const angle = step * 2.39996323;
          const distance = Math.sqrt(step) * 0.085;
          x = Math.cos(angle) * distance;
          y = Math.sin(angle) * distance;
          const nearby = new Set();
          cells(x, y, radius, key => {
            for (const index of spatial.get(key) || []) nearby.add(index);
          });
          if ([...nearby].every(index => {
            const [px, py, pr] = placed[index];
            return Math.hypot(x - px, y - py) >= radius + pr + 0.045;
          })) { nextStep = step + 1; break; }
        }
      }
      anchors.set(name, [x, y, radius]);
      placed.push([x, y, radius]);
      cells(x, y, radius + 0.045, key => {
        if (!spatial.has(key)) spatial.set(key, []);
        spatial.get(key).push(placed.length - 1);
      });
    }
    const base = new Float32Array(notes.length * 3);
    for (const [name, indices] of groups) {
      const [x, y, radius] = anchors.get(name);
      indices.sort((a, b) => hash(notes[a]) - hash(notes[b]) || notes[a].localeCompare(notes[b]));
      for (let rank = 0; rank < indices.length; rank++) {
        const i = indices[rank], angle = rank * 2.39996323 + unit(name) * TAU;
        const distance = Math.sqrt((rank + 0.5) / indices.length) * radius * 0.94;
        base[i * 3] = x + Math.cos(angle) * distance;
        base[i * 3 + 1] = y + Math.sin(angle) * distance;
        base[i * 3 + 2] = (unit(`depth-${notes[i]}`) - 0.5) * radius;
      }
    }
    positions = base.slice();
    // Keep folder identity while linked notes within that folder move closer together.
    for (let pass = 0; pass < 4; pass++) {
      const sum = new Float32Array(positions.length), count = new Uint32Array(notes.length);
      for (const [a, b] of edges) {
        if (roots[a] !== roots[b]) continue;
        for (let axis = 0; axis < 3; axis++) {
          sum[a * 3 + axis] += positions[b * 3 + axis];
          sum[b * 3 + axis] += positions[a * 3 + axis];
        }
        count[a]++;
        count[b]++;
      }
      for (let i = 0; i < notes.length; i++) {
        if (!count[i]) continue;
        for (let axis = 0; axis < 3; axis++) {
          const p = i * 3 + axis;
          positions[p] = base[p] * 0.82 + (sum[p] / count[i]) * 0.18;
        }
      }
    }
    hubs = notes.map((_, i) => i).filter(i => degrees[i] > 0)
      .sort((a, b) => degrees[b] - degrees[a] || notes[a].localeCompare(notes[b])).slice(0, 18);
    screenX = new Float32Array(notes.length);
    screenY = new Float32Array(notes.length);
    size = new Float32Array(notes.length);
    matched = null;
    selected = -1;
    hovered = -1;
    if (autoFit || !fitScale) fit();
    else invalidate();
  }

  function select(index, focus = false) {
    selected = Number.isInteger(index) && index >= 0 && index < notes.length ? index : -1;
    if (focus && selected >= 0) {
      autoFit = false;
      zoom = Math.max(zoom, 2.2);
      project();
      panX += width / 2 - screenX[selected];
      panY += height * 0.47 - screenY[selected];
    }
    invalidate();
  }

  function filter(indicesOrNull) {
    const next = indicesOrNull == null ? null : new Set(indicesOrNull.filter(i => Number.isInteger(i) && i >= 0 && i < notes.length));
    if (matched === next || (matched && next && matched.size === next.size && [...next].every(i => matched.has(i)))) return;
    matched = next;
    hovered = -1;
    canvas.style.cursor = '';
    fit();
  }

  function fit() {
    autoFit = true;
    zoom = 1;
    panX = panY = 0;
    yaw = 0.38;
    pitch = -0.22;
    fitScale = 1;
    project();
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (let i = 0; i < notes.length; i++) {
      if (matched && !matched.has(i)) continue;
      const x = screenX[i] - width / 2, y = screenY[i] - height / 2;
      minX = Math.min(minX, x); maxX = Math.max(maxX, x);
      minY = Math.min(minY, y); maxY = Math.max(maxY, y);
    }
    const side = width > 780 ? Math.min(350, width * 0.32 + 20) : 18;
    const left = side + 24, right = width - side - 24, top = 40, bottom = height - 108;
    if (Number.isFinite(minX)) {
      fitScale = Math.min((right - left) * 0.94 / Math.max(maxX - minX, 0.2),
        (bottom - top) * 0.94 / Math.max(maxY - minY, 0.2));
      if (matched && fullFitScale) fitScale = Math.min(fitScale, fullFitScale * 5);
      if (!matched) fullFitScale = fitScale;
      panX = (left + right) / 2 - width / 2 - (minX + maxX) * fitScale / 2;
      panY = (top + bottom) / 2 - height / 2 - (minY + maxY) * fitScale / 2;
    }
    invalidate();
  }

  function setFlat(value) {
    flat = !!value;
    invalidate();
  }

  function point(event) {
    const rect = canvas.getBoundingClientRect();
    return [event.clientX - rect.left, event.clientY - rect.top];
  }

  function pick(x, y) {
    let found = -1, distance = Infinity;
    for (let i = 0; i < notes.length; i++) {
      if (matched && !matched.has(i)) continue;
      const dx = x - screenX[i], dy = y - screenY[i], squared = dx * dx + dy * dy;
      const reach = Math.max(6, size[i] + 3);
      if (squared < reach * reach && squared < distance) [found, distance] = [i, squared];
    }
    return found;
  }

  function onPointerDown(event) {
    const [x, y] = point(event);
    pointer = { id: event.pointerId, x, y, startX: x, startY: y, pan: event.button === 2 || event.shiftKey, moved: false };
    canvas.setPointerCapture?.(event.pointerId);
  }

  function onPointerMove(event) {
    if (!pointer) {
      project();
      const [x, y] = point(event), next = pick(x, y);
      if (hovered !== next) {
        hovered = next;
        canvas.style.cursor = hovered < 0 ? '' : 'pointer';
        invalidate();
      }
      return;
    }
    if (pointer.id !== event.pointerId) return;
    const [x, y] = point(event), dx = x - pointer.x, dy = y - pointer.y;
    if (Math.hypot(x - pointer.startX, y - pointer.startY) > 4) pointer.moved = true;
    if (pointer.moved) {
      autoFit = false;
      hovered = -1;
      canvas.style.cursor = '';
      if (pointer.pan || flat) {
        panX += dx;
        panY += dy;
      } else {
        yaw += dx * 0.006;
        pitch = Math.max(-1.35, Math.min(1.35, pitch + dy * 0.006));
      }
      invalidate();
    }
    pointer.x = x;
    pointer.y = y;
  }

  function onPointerUp(event) {
    if (!pointer || pointer.id !== event.pointerId) return;
    if (!pointer.moved && event.button !== 2) {
      project();
      const [x, y] = point(event);
      const found = pick(x, y);
      select(found);
      onSelect(found);
    }
    pointer = null;
    canvas.releasePointerCapture?.(event.pointerId);
  }

  function onPointerCancel(event) {
    if (pointer?.id !== event.pointerId) return;
    pointer = null;
    canvas.releasePointerCapture?.(event.pointerId);
  }

  function onWheel(event) {
    event.preventDefault();
    autoFit = false;
    const [x, y] = point(event);
    const nextZoom = Math.max(0.25, Math.min(40, zoom * Math.exp(-event.deltaY * 0.001)));
    const ratio = nextZoom / zoom;
    panX += (x - width / 2 - panX) * (1 - ratio);
    panY += (y - height / 2 - panY) * (1 - ratio);
    zoom = nextZoom;
    invalidate();
  }

  function onPointerLeave() {
    if (hovered < 0) return;
    hovered = -1;
    canvas.style.cursor = '';
    invalidate();
  }

  const onContextMenu = event => event.preventDefault();
  canvas.addEventListener('pointerdown', onPointerDown);
  canvas.addEventListener('pointermove', onPointerMove);
  canvas.addEventListener('pointerup', onPointerUp);
  canvas.addEventListener('pointercancel', onPointerCancel);
  canvas.addEventListener('pointerleave', onPointerLeave);
  canvas.addEventListener('wheel', onWheel, { passive: false });
  canvas.addEventListener('contextmenu', onContextMenu);
  win.addEventListener('resize', resize);
  const observer = win.ResizeObserver ? new win.ResizeObserver(resize) : null;
  observer?.observe(canvas);
  resize();

  function destroy() {
    destroyed = true;
    if (frame) win.cancelAnimationFrame(frame);
    observer?.disconnect();
    win.removeEventListener('resize', resize);
    canvas.removeEventListener('pointerdown', onPointerDown);
    canvas.removeEventListener('pointermove', onPointerMove);
    canvas.removeEventListener('pointerup', onPointerUp);
    canvas.removeEventListener('pointercancel', onPointerCancel);
    canvas.removeEventListener('pointerleave', onPointerLeave);
    canvas.removeEventListener('wheel', onWheel);
    canvas.removeEventListener('contextmenu', onContextMenu);
  }

  function showAllEdges(value) {
    allEdges = value;
    invalidate();
  }

  return { setData, select, filter, fit, setFlat, showAllEdges, destroy };
}
