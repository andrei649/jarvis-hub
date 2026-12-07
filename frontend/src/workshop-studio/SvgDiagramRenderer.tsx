import React, { useMemo } from 'react';
import { pick, type Lang } from '../frame/strings';
import { WORKSHOP_STRINGS } from './strings';

export type DiagramFamily = 'flowchart' | 'sequence' | 'state' | 'er' | 'mindmap';

export interface DiagramNodeStyle {
  fill?: string;
  stroke?: string;
  color?: string;
}

export interface ParsedDiagramNode {
  id: string;
  label: string;
  shape: 'rect' | 'round' | 'diamond';
  style?: DiagramNodeStyle;
}

export interface ParsedDiagramEdge {
  from: string;
  to: string;
  label: string;
  style?: 'solid' | 'dotted' | 'thick';
}

export interface ParsedDiagramSubgraph {
  id: string;
  title: string;
  nodeIds: string[];
}

export interface ParsedDiagram {
  direction: 'TD' | 'LR';
  reverse?: boolean;
  nodes: ParsedDiagramNode[];
  edges: ParsedDiagramEdge[];
  subgraphs: ParsedDiagramSubgraph[];
}

export interface SequenceNote {
  placement: 'over' | 'left' | 'right';
  actors: string[];
  text: string;
  rowIndex: number;
}

export interface SequenceMessage {
  from: string;
  to: string;
  label: string;
  dotted: boolean;
  rowIndex: number;
}

export interface ParsedSequenceDiagram {
  participants: { id: string; label: string; isActor: boolean }[];
  messages: SequenceMessage[];
  notes: SequenceNote[];
  rowCount: number;
}

export interface ParsedErEntity {
  id: string;
  label: string;
  attributes: { attrType: string; name: string; keyTag: string }[];
}

export interface ParsedErRelation {
  from: string;
  to: string;
  leftCard: string;
  rightCard: string;
  dotted: boolean;
  label: string;
}

export interface ParsedMindmapNode {
  id: string;
  label: string;
  depth: number;
  parentId: string | null;
}

const SAFE_COLOR_RE = /^(?:#[0-9a-fA-F]{3,8}|[A-Za-z]{3,24}|var\(--n-[a-z0-9-]+\))$/;

function sanitizeColor(raw?: string): string | undefined {
  if (!raw) return undefined;
  const trimmed = raw.trim();
  return SAFE_COLOR_RE.test(trimmed) ? trimmed : undefined;
}

function parseStyleSpec(raw: string): DiagramNodeStyle {
  const out: DiagramNodeStyle = {};
  for (const part of raw.split(',')) {
    const idx = part.indexOf(':');
    if (idx <= 0) continue;
    const key = part.slice(0, idx).trim().toLowerCase();
    const val = sanitizeColor(part.slice(idx + 1));
    if (!val) continue;
    if (key === 'fill') out.fill = val;
    else if (key === 'stroke') out.stroke = val;
    else if (key === 'color') out.color = val;
  }
  return out;
}

function stripWrappingQuotes(label: string): string {
  const t = label.trim();
  if ((t.startsWith('"') && t.endsWith('"')) || (t.startsWith("'") && t.endsWith("'"))) {
    return t.slice(1, -1).trim();
  }
  return t;
}

export function detectDiagramKind(source: string): DiagramFamily {
  const first = (source || '')
    .split(/\r?\n/)
    .map((l) => l.trim().replace(/;+\s*$/, '').trim())
    .find((l) => l && !l.startsWith('%%'));
  if (!first) return 'flowchart';
  if (/^sequenceDiagram\b/i.test(first)) return 'sequence';
  if (/^stateDiagram(?:-v2)?\b/i.test(first)) return 'state';
  if (/^erDiagram\b/i.test(first)) return 'er';
  if (/^mindmap\b/i.test(first)) return 'mindmap';
  return 'flowchart';
}

function parseNodeToken(raw: string): { id: string; label: string; shape: 'rect' | 'round' | 'diamond'; className?: string } {
  let token = raw.trim().replace(/;+\s*$/, '').trim();
  let className: string | undefined;
  const classMatch = token.match(/^(.*?):::([A-Za-z0-9_-]+)$/);
  if (classMatch) {
    token = classMatch[1].trim();
    className = classMatch[2];
  }
  const idMatch = token.match(/^([A-Za-z0-9_-]+)(.*)$/s);
  if (!idMatch) {
    const bare = token.replace(/[^A-Za-z0-9_-]/g, '') || 'Node';
    return { id: bare, label: token || bare, shape: 'rect', className };
  }
  const id = idMatch[1];
  const rest = idMatch[2].trim();
  if (!rest) {
    return { id, label: id, shape: 'rect', className };
  }
  if (rest.startsWith('((') && rest.endsWith('))') && rest.length > 4) {
    return { id, label: stripWrappingQuotes(rest.slice(2, -2)), shape: 'round', className };
  }
  if (rest.startsWith('([') && rest.endsWith('])') && rest.length > 4) {
    return { id, label: stripWrappingQuotes(rest.slice(2, -2)), shape: 'round', className };
  }
  if (rest.startsWith('[') && rest.endsWith(']') && rest.length > 2) {
    return { id, label: stripWrappingQuotes(rest.slice(1, -1)), shape: 'rect', className };
  }
  if (rest.startsWith('(') && rest.endsWith(')') && rest.length > 2) {
    return { id, label: stripWrappingQuotes(rest.slice(1, -1)), shape: 'round', className };
  }
  if (rest.startsWith('{') && rest.endsWith('}') && rest.length > 2) {
    return { id, label: stripWrappingQuotes(rest.slice(1, -1)), shape: 'diamond', className };
  }
  return { id, label: stripWrappingQuotes(rest) || id, shape: 'rect', className };
}

interface EdgeHop {
  targetRaw: string;
  label: string;
  style: 'solid' | 'dotted' | 'thick';
}

function splitChainedEdges(line: string): { firstRaw: string; hops: EdgeHop[] } | null {
  const hops: EdgeHop[] = [];
  const parts: string[] = [];
  const arrowMeta: { label: string; style: 'solid' | 'dotted' | 'thick' }[] = [];

  let i = 0;
  let segStart = 0;
  let quote: '"' | "'" | null = null;
  let bracketDepth = 0;

  const matchArrowAt = (pos: number): { len: number; label: string; style: 'solid' | 'dotted' | 'thick' } | null => {
    const rest = line.slice(pos);
    const dottedLabeled = rest.match(/^-\.\s*([^.]+?)\s*\.+-*>/);
    if (dottedLabeled) return { len: dottedLabeled[0].length, label: dottedLabeled[1].trim(), style: 'dotted' };
    const dottedPipe = rest.match(/^-\.+-*>\s*(?:\|([^|]*)\|)?/);
    if (dottedPipe) return { len: dottedPipe[0].length, label: (dottedPipe[1] || '').trim(), style: 'dotted' };
    const thickLabeled = rest.match(/^==+\s*([^=]+?)\s*==+>/);
    if (thickLabeled) return { len: thickLabeled[0].length, label: thickLabeled[1].trim(), style: 'thick' };
    const thickPipe = rest.match(/^==+>\s*(?:\|([^|]*)\|)?/);
    if (thickPipe) return { len: thickPipe[0].length, label: (thickPipe[1] || '').trim(), style: 'thick' };
    const solidPipe = rest.match(/^--+>\s*(?:\|([^|]*)\|)?/);
    if (solidPipe) return { len: solidPipe[0].length, label: (solidPipe[1] || '').trim(), style: 'solid' };
    const solidMidPipe = rest.match(/^--+\s*\|([^|]*)\|\s*--+>/);
    if (solidMidPipe) return { len: solidMidPipe[0].length, label: (solidMidPipe[1] || '').trim(), style: 'solid' };
    const solidInline = rest.match(/^--\s+([^-|][^-\r\n]*?)\s*--+>/);
    if (solidInline) return { len: solidInline[0].length, label: solidInline[1].trim(), style: 'solid' };
    return null;
  };

  while (i < line.length) {
    const ch = line[i];
    if (quote) {
      if (ch === quote && line[i - 1] !== '\\') quote = null;
      i += 1;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      i += 1;
      continue;
    }
    if (ch === '[' || ch === '(' || ch === '{') {
      bracketDepth += 1;
      i += 1;
      continue;
    }
    if (ch === ']' || ch === ')' || ch === '}') {
      bracketDepth = Math.max(0, bracketDepth - 1);
      i += 1;
      continue;
    }
    if (bracketDepth === 0 && (ch === '-' || ch === '=')) {
      const arrow = matchArrowAt(i);
      if (arrow) {
        parts.push(line.slice(segStart, i).trim());
        arrowMeta.push({ label: arrow.label, style: arrow.style });
        i += arrow.len;
        segStart = i;
        continue;
      }
    }
    i += 1;
  }

  if (arrowMeta.length === 0) return null;
  parts.push(line.slice(segStart).trim());
  if (parts.some((p) => !p)) return null;
  for (let idx = 0; idx < arrowMeta.length; idx += 1) {
    hops.push({
      targetRaw: parts[idx + 1],
      label: arrowMeta[idx].label,
      style: arrowMeta[idx].style,
    });
  }
  return { firstRaw: parts[0], hops };
}

function splitAmpersands(segment: string): string[] {
  const out: string[] = [];
  let start = 0;
  let quote: '"' | "'" | null = null;
  let depth = 0;
  for (let i = 0; i < segment.length; i += 1) {
    const ch = segment[i];
    if (quote) {
      if (ch === quote && segment[i - 1] !== '\\') quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      continue;
    }
    if (ch === '[' || ch === '(' || ch === '{') {
      depth += 1;
    } else if (ch === ']' || ch === ')' || ch === '}') {
      depth = Math.max(0, depth - 1);
    } else if (ch === '&' && depth === 0) {
      const part = segment.slice(start, i).trim();
      if (part) out.push(part);
      start = i + 1;
    }
  }
  const tail = segment.slice(start).trim();
  if (tail) out.push(tail);
  return out;
}

export function parseSequenceDiagram(source: string): ParsedSequenceDiagram {
  const lines = (source || '')
    .split(/\r?\n/)
    .map((l) => l.trim().replace(/;+\s*$/, '').trim())
    .filter((l) => l && !l.startsWith('%%'));
  const participantMap = new Map<string, { id: string; label: string; isActor: boolean }>();
  const messages: SequenceMessage[] = [];
  const notes: SequenceNote[] = [];
  let rowIndex = 0;

  const ensureParticipant = (rawId: string, label?: string, isActor = false) => {
    const id = rawId.replace(/[^A-Za-z0-9_-]/g, '') || 'Participant';
    const existing = participantMap.get(id);
    if (!existing) {
      participantMap.set(id, { id, label: stripWrappingQuotes(label || rawId) || id, isActor });
    } else if (label && existing.label === existing.id) {
      participantMap.set(id, { ...existing, label: stripWrappingQuotes(label) || id, isActor: existing.isActor || isActor });
    }
    return id;
  };

  for (const line of lines) {
    if (/^sequenceDiagram\b/i.test(line) || /^(?:autonumber|activate|deactivate|loop|alt|else|opt|par|end)\b/i.test(line)) {
      continue;
    }
    const partMatch = line.match(/^(participant|actor)\s+([A-Za-z0-9_-]+)(?:\s+as\s+(.+))?$/i);
    if (partMatch) {
      ensureParticipant(partMatch[2], partMatch[3], partMatch[1].toLowerCase() === 'actor');
      continue;
    }
    const noteMatch = line.match(/^Note\s+(over|left of|right of)\s+([^:]+):\s*(.*)$/i);
    if (noteMatch) {
      const placementRaw = noteMatch[1].toLowerCase();
      const placement: 'over' | 'left' | 'right' =
        placementRaw === 'left of' ? 'left' : placementRaw === 'right of' ? 'right' : 'over';
      const actors = noteMatch[2]
        .split(',')
        .map((a) => ensureParticipant(a.trim()))
        .filter(Boolean);
      if (actors.length > 0) {
        notes.push({ placement, actors, text: noteMatch[3].trim(), rowIndex });
        rowIndex += 1;
      }
      continue;
    }
    const msgMatch = line.match(/^([A-Za-z0-9_-]+)\s*(--?>>?[+-]?|--?>[+-]?)\s*([A-Za-z0-9_-]+)\s*(?::\s*(.*))?$/);
    if (msgMatch) {
      const from = ensureParticipant(msgMatch[1]);
      const arrow = msgMatch[2];
      const to = ensureParticipant(msgMatch[3]);
      const label = (msgMatch[4] || '').trim();
      messages.push({
        from,
        to,
        label,
        dotted: arrow.startsWith('--'),
        rowIndex,
      });
      rowIndex += 1;
    }
  }

  return {
    participants: Array.from(participantMap.values()),
    messages,
    notes,
    rowCount: rowIndex,
  };
}

export function parseStateDiagram(source: string): ParsedDiagram & { startNodes: Set<string>; endNodes: Set<string> } {
  const lines = (source || '')
    .split(/\r?\n/)
    .map((l) => l.trim().replace(/;+\s*$/, '').trim())
    .filter((l) => l && !l.startsWith('%%'));
  let direction: 'TD' | 'LR' = 'TD';
  let reverse = false;
  const nodeMap = new Map<string, ParsedDiagramNode>();
  const edges: ParsedDiagramEdge[] = [];
  const subgraphs: ParsedDiagramSubgraph[] = [];
  const sgStack: ParsedDiagramSubgraph[] = [];
  const startNodes = new Set<string>();
  const endNodes = new Set<string>();
  let endCounter = 0;

  const ensureState = (rawToken: string, role: 'from' | 'to' | 'decl'): string => {
    const trimmed = rawToken.trim();
    if (trimmed === '[*]') {
      if (role === 'from') {
        const id = '__start__';
        startNodes.add(id);
        if (!nodeMap.has(id)) nodeMap.set(id, { id, label: 'Start', shape: 'round' });
        return id;
      }
      endCounter += 1;
      const id = `__end_${endCounter}__`;
      endNodes.add(id);
      nodeMap.set(id, { id, label: 'End', shape: 'round' });
      return id;
    }
    const cleanId = trimmed.replace(/[^A-Za-z0-9_-]/g, '') || 'State';
    if (!nodeMap.has(cleanId)) {
      nodeMap.set(cleanId, { id: cleanId, label: stripWrappingQuotes(trimmed) || cleanId, shape: 'round' });
    }
    for (const sg of sgStack) {
      if (!sg.nodeIds.includes(cleanId)) sg.nodeIds.push(cleanId);
    }
    return cleanId;
  };

  for (const line of lines) {
    if (/^stateDiagram(?:-v2)?\b/i.test(line)) continue;
    const dirMatch = line.match(/^direction\s+(TD|TB|BT|LR|RL)\b/i);
    if (dirMatch) {
      const dir = dirMatch[1].toUpperCase();
      direction = dir === 'LR' || dir === 'RL' ? 'LR' : 'TD';
      reverse = dir === 'BT' || dir === 'RL';
      continue;
    }
    if (line === '}') {
      sgStack.pop();
      continue;
    }
    const groupMatch = line.match(/^state\s+(?:"([^"]+)"\s+as\s+)?([A-Za-z0-9_-]+)\s*\{\s*$/i);
    if (groupMatch) {
      const id = groupMatch[2];
      const title = (groupMatch[1] || id).trim();
      const sg: ParsedDiagramSubgraph = { id, title, nodeIds: [] };
      subgraphs.push(sg);
      sgStack.push(sg);
      continue;
    }
    const aliasMatch = line.match(/^state\s+"([^"]+)"\s+as\s+([A-Za-z0-9_-]+)$/i);
    if (aliasMatch) {
      const id = aliasMatch[2];
      nodeMap.set(id, { id, label: aliasMatch[1].trim(), shape: 'round' });
      for (const sg of sgStack) {
        if (!sg.nodeIds.includes(id)) sg.nodeIds.push(id);
      }
      continue;
    }
    const transMatch = line.match(/^(\[\*\]|[A-Za-z0-9_-]+)\s*-->\s*(\[\*\]|[A-Za-z0-9_-]+)(?:\s*:\s*(.*))?$/);
    if (transMatch) {
      const from = ensureState(transMatch[1], 'from');
      const to = ensureState(transMatch[2], 'to');
      edges.push({ from, to, label: (transMatch[3] || '').trim(), style: 'solid' });
      continue;
    }
    const descMatch = line.match(/^([A-Za-z0-9_-]+)\s*:\s*(.+)$/);
    if (descMatch) {
      const id = ensureState(descMatch[1], 'decl');
      nodeMap.set(id, { id, label: `${id}: ${descMatch[2].trim()}`, shape: 'round' });
    }
  }

  return {
    direction,
    ...(reverse ? { reverse: true } : {}),
    nodes: Array.from(nodeMap.values()),
    edges,
    subgraphs,
    startNodes,
    endNodes,
  };
}

function formatCardinality(sym: string): string {
  if (sym.includes('{') || sym.includes('}')) {
    return sym.includes('o') ? '0..*' : '1..*';
  }
  return sym.includes('o') ? '0..1' : '1';
}

export function parseErDiagram(source: string): { entities: ParsedErEntity[]; relations: ParsedErRelation[] } {
  const rawLines = (source || '').split(/\r?\n/);
  const entities = new Map<string, ParsedErEntity>();
  const relations: ParsedErRelation[] = [];
  let activeEntity: ParsedErEntity | null = null;

  const ensureEntity = (rawName: string): ParsedErEntity => {
    const clean = stripWrappingQuotes(rawName).replace(/[^A-Za-z0-9_-]/g, '') || 'ENTITY';
    let ent = entities.get(clean);
    if (!ent) {
      ent = { id: clean, label: stripWrappingQuotes(rawName) || clean, attributes: [] };
      entities.set(clean, ent);
    }
    return ent;
  };

  for (const raw of rawLines) {
    const line = raw.trim().replace(/;+\s*$/, '').trim();
    if (!line || line.startsWith('%%') || /^erDiagram\b/i.test(line)) continue;
    if (activeEntity) {
      if (line === '}') {
        activeEntity = null;
        continue;
      }
      const attrParts = line.split(/\s+/);
      if (attrParts.length >= 2) {
        activeEntity.attributes.push({
          attrType: attrParts[0],
          name: attrParts[1],
          keyTag: attrParts.slice(2).filter((p) => /^(?:PK|FK|UK)$/i.test(p)).join(','),
        });
      }
      continue;
    }
    const blockStart = line.match(/^([A-Za-z0-9_-]+|"[^"]+")\s*\{\s*$/);
    if (blockStart) {
      activeEntity = ensureEntity(blockStart[1]);
      continue;
    }
    const relMatch = line.match(
      /^([A-Za-z0-9_-]+|"[^"]+")\s+([|o}{]{1,2})(--|\.\.)([|o}{]{1,2})\s+([A-Za-z0-9_-]+|"[^"]+")\s*(?::\s*(.*))?$/,
    );
    if (relMatch) {
      const fromEnt = ensureEntity(relMatch[1]);
      const toEnt = ensureEntity(relMatch[5]);
      relations.push({
        from: fromEnt.id,
        to: toEnt.id,
        leftCard: formatCardinality(relMatch[2]),
        dotted: relMatch[3] === '..',
        rightCard: formatCardinality(relMatch[4]),
        label: stripWrappingQuotes(relMatch[6] || ''),
      });
    }
  }

  return { entities: Array.from(entities.values()), relations };
}

function cleanMindmapToken(raw: string, idx: number, seen: Set<string>): { id: string; label: string } {
  const trimmed = raw.trim();
  const wrapped = trimmed.match(
    /^([A-Za-z0-9_-]+)?\s*(?:\(\((.+)\)\)|\{\{(.+)\}\}|\(\[(.+)\]\)|\[(.+)\]|\((.+)\))$/,
  );
  let baseId = '';
  let label = trimmed;
  if (wrapped) {
    baseId = wrapped[1] || '';
    label = stripWrappingQuotes(
      wrapped[2] || wrapped[3] || wrapped[4] || wrapped[5] || wrapped[6] || trimmed,
    );
  } else {
    label = stripWrappingQuotes(trimmed);
  }
  const slug = (baseId || label.replace(/[^A-Za-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '') || `topic-${idx}`).slice(0, 48);
  let unique = slug;
  let suffix = 2;
  while (seen.has(unique)) {
    unique = `${slug}-${suffix}`;
    suffix += 1;
  }
  seen.add(unique);
  return { id: unique, label: label || unique };
}

export function parseMindmap(source: string): ParsedMindmapNode[] {
  const rawLines = (source || '').split(/\r?\n/);
  const items: { indent: number; id: string; label: string }[] = [];
  const seen = new Set<string>();
  let headerSeen = false;

  for (const raw of rawLines) {
    if (!raw.trim() || raw.trim().startsWith('%%')) continue;
    if (!headerSeen && /^mindmap\b/i.test(raw.trim())) {
      headerSeen = true;
      continue;
    }
    if (/^::icon\b/i.test(raw.trim())) continue;
    const expanded = raw.replace(/\t/g, '  ');
    const indent = expanded.length - expanded.trimStart().length;
    const { id, label } = cleanMindmapToken(expanded.trim(), items.length + 1, seen);
    items.push({ indent, id, label });
  }

  const nodes: ParsedMindmapNode[] = [];
  const stack: { indent: number; depth: number; id: string }[] = [];
  for (const item of items) {
    while (stack.length > 0 && stack[stack.length - 1].indent >= item.indent) {
      stack.pop();
    }
    const parent = stack[stack.length - 1] || null;
    const depth = parent ? parent.depth + 1 : 0;
    nodes.push({ id: item.id, label: item.label, depth, parentId: parent ? parent.id : null });
    stack.push({ indent: item.indent, depth, id: item.id });
  }
  return nodes;
}

export function parseFlowchart(source: string): ParsedDiagram {
  const kind = detectDiagramKind(source);
  if (kind === 'sequence') {
    const seq = parseSequenceDiagram(source);
    return {
      direction: 'LR',
      nodes: seq.participants.map((p) => ({ id: p.id, label: p.label, shape: p.isActor ? 'round' : 'rect' })),
      edges: seq.messages.map((m) => ({
        from: m.from,
        to: m.to,
        label: m.label,
        style: m.dotted ? 'dotted' : 'solid',
      })),
      subgraphs: [],
    };
  }
  if (kind === 'state') {
    const st = parseStateDiagram(source);
    return {
      direction: st.direction,
      ...(st.reverse ? { reverse: true } : {}),
      nodes: st.nodes.filter((n) => !st.startNodes.has(n.id) && !st.endNodes.has(n.id)),
      edges: st.edges,
      subgraphs: st.subgraphs,
    };
  }
  if (kind === 'er') {
    const er = parseErDiagram(source);
    return {
      direction: 'LR',
      nodes: er.entities.map((e) => ({ id: e.id, label: e.label, shape: 'rect' })),
      edges: er.relations.map((r) => ({
        from: r.from,
        to: r.to,
        label: r.label,
        style: r.dotted ? 'dotted' : 'solid',
      })),
      subgraphs: [],
    };
  }
  if (kind === 'mindmap') {
    const mm = parseMindmap(source);
    return {
      direction: 'LR',
      nodes: mm.map((n) => ({ id: n.id, label: n.label, shape: n.depth === 0 ? 'round' : 'rect' })),
      edges: mm
        .filter((n) => n.parentId !== null)
        .map((n) => ({ from: n.parentId!, to: n.id, label: '', style: 'solid' })),
      subgraphs: [],
    };
  }

  const lines = (source || '')
    .split(/\r?\n/)
    .map((l) => l.trim().replace(/;+\s*$/, '').trim())
    .filter((l) => l && !l.startsWith('%%'));
  let direction: 'TD' | 'LR' = 'TD';
  let reverseMain = false;
  const nodeMap = new Map<string, ParsedDiagramNode>();
  const nodeClasses = new Map<string, string>();
  const classDefs = new Map<string, DiagramNodeStyle>();
  const inlineStyles = new Map<string, DiagramNodeStyle>();
  const edges: ParsedDiagramEdge[] = [];
  const subgraphs: ParsedDiagramSubgraph[] = [];
  const subgraphStack: ParsedDiagramSubgraph[] = [];

  const upsertNode = (parsed: { id: string; label: string; shape: 'rect' | 'round' | 'diamond'; className?: string }) => {
    const prev = nodeMap.get(parsed.id);
    if (!prev || parsed.label !== parsed.id) {
      nodeMap.set(parsed.id, { id: parsed.id, label: parsed.label, shape: parsed.shape });
    }
    if (parsed.className) {
      nodeClasses.set(parsed.id, parsed.className);
    }
    for (const sg of subgraphStack) {
      if (!sg.nodeIds.includes(parsed.id)) {
        sg.nodeIds.push(parsed.id);
      }
    }
  };

  for (const line of lines) {
    const header = line.match(/^(?:graph|flowchart)\s+(TD|TB|BT|LR|RL)\b/i);
    if (header) {
      const dir = header[1].toUpperCase();
      direction = dir === 'LR' || dir === 'RL' ? 'LR' : 'TD';
      reverseMain = dir === 'BT' || dir === 'RL';
      continue;
    }
    const subgraphMatch = line.match(/^subgraph\s+(.+)$/i);
    if (subgraphMatch) {
      const spec = subgraphMatch[1].trim();
      const bracketed = spec.match(/^([A-Za-z0-9_-]+)\s*\[(.+)\]$/);
      const sgId = bracketed ? bracketed[1] : (spec.match(/^[A-Za-z0-9_-]+$/) ? spec : `sg-${subgraphs.length + 1}`);
      const sgTitle = stripWrappingQuotes(bracketed ? bracketed[2] : spec) || sgId;
      const sg: ParsedDiagramSubgraph = { id: sgId, title: sgTitle, nodeIds: [] };
      subgraphs.push(sg);
      subgraphStack.push(sg);
      continue;
    }
    if (/^end$/i.test(line)) {
      subgraphStack.pop();
      continue;
    }
    const dirMatch = line.match(/^direction\s+(TD|TB|BT|LR|RL)\b/i);
    if (dirMatch) {
      if (subgraphStack.length === 0) {
        const dir = dirMatch[1].toUpperCase();
        direction = dir === 'LR' || dir === 'RL' ? 'LR' : 'TD';
        reverseMain = dir === 'BT' || dir === 'RL';
      }
      continue;
    }
    const classDefMatch = line.match(/^classDef\s+([A-Za-z0-9_-]+)\s+(.+)$/i);
    if (classDefMatch) {
      classDefs.set(classDefMatch[1], parseStyleSpec(classDefMatch[2]));
      continue;
    }
    const classAssignMatch = line.match(/^class\s+([A-Za-z0-9_,\s-]+)\s+([A-Za-z0-9_-]+)$/i);
    if (classAssignMatch) {
      const cls = classAssignMatch[2];
      for (const rawId of classAssignMatch[1].split(',')) {
        const id = rawId.trim();
        if (id) nodeClasses.set(id, cls);
      }
      continue;
    }
    const styleMatch = line.match(/^style\s+([A-Za-z0-9_-]+)\s+(.+)$/i);
    if (styleMatch) {
      inlineStyles.set(styleMatch[1], {
        ...(inlineStyles.get(styleMatch[1]) || {}),
        ...parseStyleSpec(styleMatch[2]),
      });
      continue;
    }

    const chain = splitChainedEdges(line);
    if (chain) {
      let prevGroup = splitAmpersands(chain.firstRaw).map(parseNodeToken);
      prevGroup.forEach(upsertNode);
      for (const hop of chain.hops) {
        const nextGroup = splitAmpersands(hop.targetRaw).map(parseNodeToken);
        nextGroup.forEach(upsertNode);
        for (const fromNode of prevGroup) {
          for (const toNode of nextGroup) {
            edges.push({ from: fromNode.id, to: toNode.id, label: hop.label, style: hop.style });
          }
        }
        prevGroup = nextGroup;
      }
      continue;
    }

    if (/^[A-Za-z0-9_-]+(?:\s*[\[\(\{]|:::)/.test(line)) {
      upsertNode(parseNodeToken(line));
    }
  }

  const nodes = Array.from(nodeMap.values()).map((node) => {
    const clsName = nodeClasses.get(node.id);
    const fromClass = clsName ? classDefs.get(clsName) : undefined;
    const fromInline = inlineStyles.get(node.id);
    const merged: DiagramNodeStyle = { ...(fromClass || {}), ...(fromInline || {}) };
    return Object.keys(merged).length > 0 ? { ...node, style: merged } : node;
  });

  return reverseMain
    ? { direction, reverse: true, nodes, edges, subgraphs }
    : { direction, nodes, edges, subgraphs };
}

function computeLayeredLayout(parsed: ParsedDiagram) {
  const { nodes, edges, direction, reverse, subgraphs } = parsed;
  if (nodes.length === 0) return null;
  const rank = new Map<string, number>();
  nodes.forEach((n) => rank.set(n.id, 0));
  for (let pass = 0; pass < Math.min(nodes.length, 12); pass += 1) {
    for (const e of edges) {
      if (e.from === e.to) continue;
      const rFrom = rank.get(e.from) ?? 0;
      const rTo = rank.get(e.to) ?? 0;
      if (rTo <= rFrom && rFrom < 10) {
        rank.set(e.to, rFrom + 1);
      }
    }
  }
  const layers = new Map<number, typeof nodes>();
  for (const n of nodes) {
    const r = rank.get(n.id) ?? 0;
    const list = layers.get(r) || [];
    list.push(n);
    layers.set(r, list);
  }
  const sortedRanks = Array.from(layers.keys()).sort((a, b) => (reverse ? b - a : a - b));
  const nodeW = 184;
  const nodeH = 46;
  const gapMain = direction === 'LR' ? 236 : 96;
  const gapCross = direction === 'LR' ? 76 : 212;
  const pad = subgraphs.length > 0 ? 36 : 28;

  const coords = new Map<string, { x: number; y: number; w: number; h: number }>();
  let maxCrossCount = 1;
  sortedRanks.forEach((r) => {
    const count = (layers.get(r) || []).length;
    if (count > maxCrossCount) maxCrossCount = count;
  });

  sortedRanks.forEach((r, rankIdx) => {
    const group = layers.get(r) || [];
    group.forEach((n, idx) => {
      const offset = (maxCrossCount - group.length) * (gapCross / 2);
      if (direction === 'LR') {
        coords.set(n.id, {
          x: pad + rankIdx * gapMain,
          y: pad + offset + idx * gapCross,
          w: nodeW,
          h: nodeH,
        });
      } else {
        coords.set(n.id, {
          x: pad + offset + idx * gapCross,
          y: pad + rankIdx * gapMain,
          w: nodeW,
          h: nodeH,
        });
      }
    });
  });

  const width = direction === 'LR'
    ? pad * 2 + Math.max(1, sortedRanks.length - 1) * gapMain + nodeW
    : pad * 2 + Math.max(1, maxCrossCount - 1) * gapCross + nodeW;
  const height = direction === 'LR'
    ? pad * 2 + Math.max(1, maxCrossCount - 1) * gapCross + nodeH
    : pad * 2 + Math.max(1, sortedRanks.length - 1) * gapMain + nodeH;

  return { coords, width: Math.max(width, 320), height: Math.max(height, 140), direction };
}

export interface SvgDiagramRendererProps {
  source: string;
  lang: Lang | string;
  selectedNodeId?: string | null;
  commentedAnchors?: ReadonlySet<string>;
  onSelectNode?: (nodeId: string, label: string) => void;
}

export function SvgDiagramRenderer({
  source,
  lang,
  selectedNodeId,
  commentedAnchors,
  onSelectNode,
}: SvgDiagramRendererProps) {
  const s = pick(WORKSHOP_STRINGS, lang);
  const kind = useMemo(() => detectDiagramKind(source), [source]);

  const sequenceData = useMemo(() => (kind === 'sequence' ? parseSequenceDiagram(source) : null), [kind, source]);
  const stateData = useMemo(() => (kind === 'state' ? parseStateDiagram(source) : null), [kind, source]);
  const erData = useMemo(() => (kind === 'er' ? parseErDiagram(source) : null), [kind, source]);
  const mindmapData = useMemo(() => (kind === 'mindmap' ? parseMindmap(source) : null), [kind, source]);
  const flowchartData = useMemo(
    () => (kind === 'flowchart' ? parseFlowchart(source) : null),
    [kind, source],
  );

  const markerId = 'n-ws-arrow';

  const makeInteractiveProps = (id: string, rawLabel: string, displayLabel: string) => {
    const isSelected = selectedNodeId === id;
    return {
      role: onSelectNode ? ('button' as const) : undefined,
      tabIndex: onSelectNode ? 0 : undefined,
      'aria-label': onSelectNode ? displayLabel : undefined,
      'aria-pressed': onSelectNode ? isSelected : undefined,
      onClick: () => onSelectNode?.(id, rawLabel),
      onKeyDown: (event: React.KeyboardEvent) => {
        if (onSelectNode && (event.key === 'Enter' || event.key === ' ')) {
          event.preventDefault();
          onSelectNode(id, rawLabel);
        }
      },
      style: { cursor: onSelectNode ? 'pointer' : 'default' },
    };
  };

  if (kind === 'sequence' && sequenceData) {
    if (sequenceData.participants.length === 0) {
      return <p className="n-ws-empty">{s.diagramEmpty}</p>;
    }
    const colGap = 196;
    const boxW = 148;
    const boxH = 42;
    const padX = 32;
    const topY = 24;
    const rowGap = 54;
    const width = Math.max(360, padX * 2 + (sequenceData.participants.length - 1) * colGap + boxW);
    const height = Math.max(180, topY + boxH + 40 + sequenceData.rowCount * rowGap + 28);
    const centerMap = new Map<string, number>();
    sequenceData.participants.forEach((p, idx) => {
      centerMap.set(p.id, padX + idx * colGap + boxW / 2);
    });
    const labelCounts = new Map<string, number>();
    sequenceData.participants.forEach((p) => labelCounts.set(p.label, (labelCounts.get(p.label) || 0) + 1));

    return (
      <div className="n-ws-diagram" data-diagram-kind="sequence" data-diagram-direction="LR">
        <svg
          className="n-ws-diagram__svg"
          viewBox={`0 0 ${width} ${height}`}
          role={onSelectNode ? 'group' : 'img'}
          aria-label={s.diagramSequenceAria}
        >
          <defs>
            <marker id={markerId} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M 0 1 L 10 5 L 0 9 z" fill="var(--n-text-2)" />
            </marker>
          </defs>

          {sequenceData.participants.map((p) => {
            const cx = centerMap.get(p.id) || 0;
            return (
              <line
                key={`lifeline-${p.id}`}
                x1={cx}
                y1={topY + boxH}
                x2={cx}
                y2={height - 20}
                stroke="var(--n-rule)"
                strokeDasharray="4 4"
              />
            );
          })}

          {sequenceData.messages.map((msg, idx) => {
            const x1 = centerMap.get(msg.from) ?? padX;
            const x2 = centerMap.get(msg.to) ?? padX;
            const y = topY + boxH + 38 + msg.rowIndex * rowGap;
            const isSelf = msg.from === msg.to;
            const d = isSelf
              ? `M ${x1} ${y - 8} L ${x1 + 42} ${y - 8} L ${x1 + 42} ${y + 12} L ${x1} ${y + 12}`
              : `M ${x1} ${y} L ${x2} ${y}`;
            const labelX = isSelf ? x1 + 48 : (x1 + x2) / 2;
            const labelY = isSelf ? y + 4 : y - 8;
            return (
              <g key={`msg-${idx}`} data-sequence-msg={idx}>
                <path
                  d={d}
                  data-edge-style={msg.dotted ? 'dotted' : 'solid'}
                  fill="none"
                  stroke="var(--n-rule-heavy)"
                  strokeWidth="1.5"
                  strokeDasharray={msg.dotted ? '5 4' : undefined}
                  markerEnd={`url(#${markerId})`}
                />
                {msg.label && (
                  <text
                    x={labelX}
                    y={labelY}
                    textAnchor={isSelf ? 'start' : 'middle'}
                    fill="var(--n-text-2)"
                    fontSize="12"
                    fontFamily="var(--n-font-ui)"
                  >
                    {msg.label.slice(0, 42)}
                  </text>
                )}
              </g>
            );
          })}

          {sequenceData.notes.map((note, idx) => {
            const xs = note.actors.map((a) => centerMap.get(a) ?? padX);
            const minX = Math.min(...xs);
            const maxX = Math.max(...xs);
            const y = topY + boxH + 20 + note.rowIndex * rowGap;
            const w = note.placement === 'over' && xs.length > 1 ? maxX - minX + 110 : 144;
            const x = note.placement === 'left'
              ? Math.max(8, minX - w - 12)
              : note.placement === 'right'
                ? maxX + 12
                : (minX + maxX) / 2 - w / 2;
            return (
              <g key={`note-${idx}`} data-sequence-note={idx}>
                <rect x={x} y={y} width={w} height={30} rx={4} fill="var(--n-emph-wash)" stroke="var(--n-rule-field)" />
                <text x={x + w / 2} y={y + 19} textAnchor="middle" fill="var(--n-text)" fontSize="11.5" fontFamily="var(--n-font-ui)">
                  {note.text.slice(0, 38)}
                </text>
              </g>
            );
          })}

          {sequenceData.participants.map((p, idx) => {
            const x = padX + idx * colGap;
            const displayLabel = (labelCounts.get(p.label) || 0) > 1 ? `${p.label} (${p.id})` : p.label;
            const isSelected = selectedNodeId === p.id;
            const hasComment = commentedAnchors?.has(p.id);
            return (
              <g
                key={p.id}
                className="n-ws-diagram__node"
                data-node-id={p.id}
                data-node-shape={p.isActor ? 'round' : 'rect'}
                {...makeInteractiveProps(p.id, p.label, displayLabel)}
              >
                <rect
                  x={x}
                  y={topY}
                  width={boxW}
                  height={boxH}
                  rx={p.isActor ? 20 : 4}
                  fill={isSelected ? 'var(--n-emph-wash)' : 'var(--n-sheet)'}
                  stroke={isSelected ? 'var(--n-accent)' : 'var(--n-rule-field)'}
                  strokeWidth={isSelected ? '2' : '1.25'}
                />
                <text
                  x={x + boxW / 2}
                  y={topY + 25}
                  textAnchor="middle"
                  fill="var(--n-text)"
                  fontSize="12.5"
                  fontFamily="var(--n-font-ui)"
                >
                  {displayLabel.slice(0, 22)}
                </text>
                {hasComment && <circle cx={x + boxW - 8} cy={topY + 8} r="5" fill="var(--n-warn)" />}
              </g>
            );
          })}
        </svg>
        {onSelectNode && <p className="n-ws-hint">{s.diagramNodeHint}</p>}
      </div>
    );
  }

  if (kind === 'er' && erData) {
    if (erData.entities.length === 0) {
      return <p className="n-ws-empty">{s.diagramEmpty}</p>;
    }
    const cols = Math.min(3, Math.max(1, erData.entities.length));
    const cardW = 216;
    const gapX = 284;
    const pad = 32;
    const rowHeights: number[] = [];
    erData.entities.forEach((ent, idx) => {
      const row = Math.floor(idx / cols);
      const h = 38 + Math.max(1, ent.attributes.length) * 22;
      rowHeights[row] = Math.max(rowHeights[row] || 0, h);
    });
    const coords = new Map<string, { x: number; y: number; w: number; h: number }>();
    let curY = pad;
    const rowTops: number[] = [];
    for (let r = 0; r < rowHeights.length; r += 1) {
      rowTops[r] = curY;
      curY += rowHeights[r] + 72;
    }
    erData.entities.forEach((ent, idx) => {
      const col = idx % cols;
      const row = Math.floor(idx / cols);
      const h = 38 + Math.max(1, ent.attributes.length) * 22;
      coords.set(ent.id, { x: pad + col * gapX, y: rowTops[row], w: cardW, h });
    });
    const width = Math.max(360, pad * 2 + (cols - 1) * gapX + cardW);
    const height = Math.max(180, curY - 40);

    return (
      <div className="n-ws-diagram" data-diagram-kind="er" data-diagram-direction="LR">
        <svg
          className="n-ws-diagram__svg"
          viewBox={`0 0 ${width} ${height}`}
          role={onSelectNode ? 'group' : 'img'}
          aria-label={s.diagramErAria}
        >
          {erData.relations.map((rel, idx) => {
            const a = coords.get(rel.from);
            const b = coords.get(rel.to);
            if (!a || !b) return null;
            const sameRow = Math.abs(a.y - b.y) < 12;
            const x1 = sameRow ? (a.x < b.x ? a.x + a.w : a.x) : a.x + a.w / 2;
            const y1 = sameRow ? a.y + a.h / 2 : (a.y < b.y ? a.y + a.h : a.y);
            const x2 = sameRow ? (a.x < b.x ? b.x : b.x + b.w) : b.x + b.w / 2;
            const y2 = sameRow ? b.y + b.h / 2 : (a.y < b.y ? b.y : b.y + b.h);
            const mx = (x1 + x2) / 2;
            const my = (y1 + y2) / 2;
            const labelText = [rel.leftCard, rel.label, rel.rightCard].filter(Boolean).join(' · ');
            return (
              <g key={`er-rel-${idx}`} data-er-relation={idx}>
                <path
                  d={`M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`}
                  fill="none"
                  stroke="var(--n-rule-heavy)"
                  strokeWidth="1.5"
                  strokeDasharray={rel.dotted ? '5 4' : undefined}
                />
                {labelText && (
                  <text x={mx} y={my - 6} textAnchor="middle" fill="var(--n-text-2)" fontSize="11.5" fontFamily="var(--n-font-ui)">
                    {labelText.slice(0, 38)}
                  </text>
                )}
              </g>
            );
          })}

          {erData.entities.map((ent) => {
            const box = coords.get(ent.id);
            if (!box) return null;
            const isSelected = selectedNodeId === ent.id;
            const hasComment = commentedAnchors?.has(ent.id);
            return (
              <g
                key={ent.id}
                className="n-ws-diagram__node"
                data-node-id={ent.id}
                data-node-shape="rect"
                {...makeInteractiveProps(ent.id, ent.label, ent.label)}
              >
                <rect
                  x={box.x}
                  y={box.y}
                  width={box.w}
                  height={box.h}
                  rx={6}
                  fill={isSelected ? 'var(--n-emph-wash)' : 'var(--n-sheet)'}
                  stroke={isSelected ? 'var(--n-accent)' : 'var(--n-rule-field)'}
                  strokeWidth={isSelected ? '2' : '1.25'}
                />
                <line
                  x1={box.x}
                  y1={box.y + 30}
                  x2={box.x + box.w}
                  y2={box.y + 30}
                  stroke="var(--n-rule-field)"
                />
                <text
                  x={box.x + 10}
                  y={box.y + 20}
                  fill="var(--n-text)"
                  fontSize="12.5"
                  fontWeight="600"
                  fontFamily="var(--n-font-ui)"
                >
                  {ent.label.slice(0, 24)}
                </text>
                {ent.attributes.length === 0 ? (
                  <text x={box.x + 10} y={box.y + 49} fill="var(--n-text-3)" fontSize="11" fontFamily="var(--n-font-mono)">
                    (entity)
                  </text>
                ) : (
                  ent.attributes.map((attr, aIdx) => (
                    <text
                      key={`${ent.id}-attr-${aIdx}`}
                      x={box.x + 10}
                      y={box.y + 49 + aIdx * 22}
                      fill="var(--n-text-2)"
                      fontSize="11.5"
                      fontFamily="var(--n-font-mono)"
                    >
                      {`${attr.attrType} ${attr.name}${attr.keyTag ? ` [${attr.keyTag}]` : ''}`.slice(0, 28)}
                    </text>
                  ))
                )}
                {hasComment && <circle cx={box.x + box.w - 8} cy={box.y + 10} r="5" fill="var(--n-warn)" />}
              </g>
            );
          })}
        </svg>
        {onSelectNode && <p className="n-ws-hint">{s.diagramNodeHint}</p>}
      </div>
    );
  }

  if (kind === 'mindmap' && mindmapData) {
    if (mindmapData.length === 0) {
      return <p className="n-ws-empty">{s.diagramEmpty}</p>;
    }
    const childrenMap = new Map<string | null, ParsedMindmapNode[]>();
    for (const node of mindmapData) {
      const list = childrenMap.get(node.parentId) || [];
      list.push(node);
      childrenMap.set(node.parentId, list);
    }
    const nodeW = 172;
    const nodeH = 40;
    const gapX = 220;
    const rowH = 58;
    const pad = 28;
    const coords = new Map<string, { x: number; y: number; w: number; h: number }>();
    let leafRow = 0;
    let maxDepth = 0;

    const placeSubtree = (node: ParsedMindmapNode): number => {
      if (node.depth > maxDepth) maxDepth = node.depth;
      const kids = childrenMap.get(node.id) || [];
      let centerY: number;
      if (kids.length === 0) {
        centerY = pad + leafRow * rowH + nodeH / 2;
        leafRow += 1;
      } else {
        const kidYs = kids.map(placeSubtree);
        centerY = (kidYs[0] + kidYs[kidYs.length - 1]) / 2;
      }
      coords.set(node.id, {
        x: pad + node.depth * gapX,
        y: centerY - nodeH / 2,
        w: nodeW,
        h: nodeH,
      });
      return centerY;
    };

    for (const root of childrenMap.get(null) || []) {
      placeSubtree(root);
    }
    const width = Math.max(340, pad * 2 + maxDepth * gapX + nodeW);
    const height = Math.max(150, pad * 2 + Math.max(1, leafRow - 1) * rowH + nodeH);
    const labelCounts = new Map<string, number>();
    mindmapData.forEach((n) => labelCounts.set(n.label, (labelCounts.get(n.label) || 0) + 1));

    return (
      <div className="n-ws-diagram" data-diagram-kind="mindmap" data-diagram-direction="LR">
        <svg
          className="n-ws-diagram__svg"
          viewBox={`0 0 ${width} ${height}`}
          role={onSelectNode ? 'group' : 'img'}
          aria-label={s.diagramMindmapAria}
        >
          {mindmapData.map((node) => {
            if (!node.parentId) return null;
            const pBox = coords.get(node.parentId);
            const cBox = coords.get(node.id);
            if (!pBox || !cBox) return null;
            const x1 = pBox.x + pBox.w;
            const y1 = pBox.y + pBox.h / 2;
            const x2 = cBox.x;
            const y2 = cBox.y + cBox.h / 2;
            const mx = (x1 + x2) / 2;
            return (
              <path
                key={`mm-edge-${node.id}`}
                d={`M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`}
                fill="none"
                stroke="var(--n-rule-heavy)"
                strokeWidth="1.5"
              />
            );
          })}
          {mindmapData.map((node) => {
            const box = coords.get(node.id);
            if (!box) return null;
            const displayLabel = (labelCounts.get(node.label) || 0) > 1 ? `${node.label} (${node.id})` : node.label;
            const isSelected = selectedNodeId === node.id;
            const isRoot = node.depth === 0;
            const hasComment = commentedAnchors?.has(node.id);
            return (
              <g
                key={node.id}
                className="n-ws-diagram__node"
                data-node-id={node.id}
                data-node-depth={node.depth}
                {...makeInteractiveProps(node.id, node.label, displayLabel)}
              >
                <rect
                  x={box.x}
                  y={box.y}
                  width={box.w}
                  height={box.h}
                  rx={isRoot ? 20 : 8}
                  fill={isSelected ? 'var(--n-emph-wash)' : 'var(--n-sheet)'}
                  stroke={isSelected || isRoot ? 'var(--n-accent)' : 'var(--n-rule-field)'}
                  strokeWidth={isSelected || isRoot ? '2' : '1.25'}
                />
                <text
                  x={box.x + box.w / 2}
                  y={box.y + 24}
                  textAnchor="middle"
                  fill="var(--n-text)"
                  fontWeight={isRoot ? '600' : '400'}
                  fontSize="12"
                  fontFamily="var(--n-font-ui)"
                >
                  {displayLabel.slice(0, 22)}
                </text>
                {hasComment && <circle cx={box.x + box.w - 8} cy={box.y + 8} r="5" fill="var(--n-warn)" />}
              </g>
            );
          })}
        </svg>
        {onSelectNode && <p className="n-ws-hint">{s.diagramNodeHint}</p>}
      </div>
    );
  }

  const activeParsed = kind === 'state' && stateData ? stateData : flowchartData;
  const layout = useMemo(
    () => (activeParsed ? computeLayeredLayout(activeParsed) : null),
    [activeParsed],
  );

  if (!activeParsed || !layout) {
    return <p className="n-ws-empty">{s.diagramEmpty}</p>;
  }

  const labelCounts = new Map<string, number>();
  activeParsed.nodes.forEach((node) => {
    labelCounts.set(node.label, (labelCounts.get(node.label) || 0) + 1);
  });

  return (
    <div
      className="n-ws-diagram"
      data-diagram-kind={kind}
      data-diagram-direction={layout.direction}
    >
      <svg
        className="n-ws-diagram__svg"
        viewBox={`0 0 ${layout.width} ${layout.height}`}
        role={onSelectNode ? 'group' : 'img'}
        aria-label={kind === 'state' ? s.diagramStateAria : s.diagramAriaLabel}
      >
        <defs>
          <marker
            id={markerId}
            viewBox="0 0 10 10"
            refX="9"
            refY="5"
            markerWidth="7"
            markerHeight="7"
            orient="auto-start-reverse"
          >
            <path d="M 0 1 L 10 5 L 0 9 z" fill="var(--n-text-2)" />
          </marker>
        </defs>

        {activeParsed.subgraphs.map((sg) => {
          const boxes = sg.nodeIds.map((id) => layout.coords.get(id)).filter((b): b is NonNullable<typeof b> => Boolean(b));
          if (boxes.length === 0) return null;
          const minX = Math.min(...boxes.map((b) => b.x)) - 12;
          const minY = Math.min(...boxes.map((b) => b.y)) - 24;
          const maxX = Math.max(...boxes.map((b) => b.x + b.w)) + 12;
          const maxY = Math.max(...boxes.map((b) => b.y + b.h)) + 12;
          return (
            <g key={`sg-${sg.id}`} data-subgraph-id={sg.id}>
              <rect
                x={minX}
                y={minY}
                width={maxX - minX}
                height={maxY - minY}
                rx={6}
                fill="none"
                stroke="var(--n-rule)"
                strokeDasharray="4 3"
              />
              <text
                x={minX + 8}
                y={minY + 14}
                fill="var(--n-text-3)"
                fontSize="12"
                fontFamily="var(--n-font-ui)"
              >
                {sg.title.slice(0, 36)}
              </text>
            </g>
          );
        })}

        {activeParsed.edges.map((edge, idx) => {
          const a = layout.coords.get(edge.from);
          const b = layout.coords.get(edge.to);
          if (!a || !b) return null;
          const isLR = layout.direction === 'LR';
          const x1 = isLR ? (a.x > b.x ? a.x : a.x + a.w) : a.x + a.w / 2;
          const y1 = isLR ? a.y + a.h / 2 : (a.y > b.y ? a.y : a.y + a.h);
          const x2 = isLR ? (a.x > b.x ? b.x + b.w : b.x) : b.x + b.w / 2;
          const y2 = isLR ? b.y + b.h / 2 : (a.y > b.y ? b.y + b.h : b.y);
          const cx1 = isLR ? (x1 + x2) / 2 : x1;
          const cy1 = isLR ? y1 : (y1 + y2) / 2;
          const cx2 = isLR ? (x1 + x2) / 2 : x2;
          const cy2 = isLR ? y2 : (y1 + y2) / 2;
          const d = `M ${x1} ${y1} C ${cx1} ${cy1}, ${cx2} ${cy2}, ${x2} ${y2}`;
          const mx = (x1 + x2) / 2;
          const my = (y1 + y2) / 2 - 6;
          return (
            <g key={`${edge.from}-${edge.to}-${idx}`}>
              <path
                d={d}
                data-edge-style={edge.style || 'solid'}
                fill="none"
                stroke="var(--n-rule-heavy)"
                strokeWidth={edge.style === 'thick' ? '2.6' : '1.5'}
                strokeDasharray={edge.style === 'dotted' ? '5 4' : undefined}
                markerEnd={`url(#${markerId})`}
              />
              {edge.label && (
                <text
                  x={mx}
                  y={my}
                  textAnchor="middle"
                  fill="var(--n-text-2)"
                  fontSize="12"
                  fontFamily="var(--n-font-ui)"
                >
                  {edge.label.slice(0, 26)}
                </text>
              )}
            </g>
          );
        })}

        {activeParsed.nodes.map((node) => {
          const box = layout.coords.get(node.id);
          if (!box) return null;
          const isStartPseudo = kind === 'state' && stateData?.startNodes.has(node.id);
          const isEndPseudo = kind === 'state' && stateData?.endNodes.has(node.id);
          const cx = box.x + box.w / 2;
          const cy = box.y + box.h / 2;

          if (isStartPseudo || isEndPseudo) {
            return (
              <g key={node.id} data-state-pseudo={isStartPseudo ? 'start' : 'end'}>
                {isEndPseudo && (
                  <circle cx={cx} cy={cy} r={12} fill="none" stroke="var(--n-text)" strokeWidth="2" />
                )}
                <circle cx={cx} cy={cy} r={isStartPseudo ? 10 : 7} fill="var(--n-text)" />
              </g>
            );
          }

          const displayLabel = (labelCounts.get(node.label) || 0) > 1 ? `${node.label} (${node.id})` : node.label;
          const isSelected = selectedNodeId === node.id;
          const hasComment = commentedAnchors?.has(node.id);
          const rx = kind === 'state' ? 14 : node.shape === 'round' ? 22 : 4;
          const fill = isSelected ? 'var(--n-emph-wash)' : (node.style?.fill || 'var(--n-sheet)');
          const stroke = isSelected ? 'var(--n-accent)' : (node.style?.stroke || 'var(--n-rule-field)');
          const strokeWidth = isSelected ? '2' : '1.25';
          const diamondPoints = `${cx},${box.y - 4} ${box.x + box.w + 6},${cy} ${cx},${box.y + box.h + 4} ${box.x - 6},${cy}`;
          return (
            <g
              key={node.id}
              className="n-ws-diagram__node"
              data-node-id={node.id}
              data-node-shape={node.shape}
              {...makeInteractiveProps(node.id, node.label, displayLabel)}
            >
              {node.shape === 'diamond' ? (
                <polygon
                  points={diamondPoints}
                  fill={fill}
                  stroke={stroke}
                  strokeWidth={strokeWidth}
                />
              ) : (
                <rect
                  x={box.x}
                  y={box.y}
                  width={box.w}
                  height={box.h}
                  rx={rx}
                  fill={fill}
                  stroke={stroke}
                  strokeWidth={strokeWidth}
                />
              )}
              <foreignObject x={box.x + 6} y={box.y + box.h / 2 - 10} width={box.w - 12} height={20}>
                <div
                  className="n-ws-diagram__label"
                  title={displayLabel}
                  style={node.style?.color ? { color: node.style.color } : undefined}
                >
                  {displayLabel}
                </div>
              </foreignObject>
              {hasComment && (
                <circle
                  cx={box.x + box.w - 8}
                  cy={box.y + 8}
                  r="5"
                  fill="var(--n-warn)"
                />
              )}
            </g>
          );
        })}
      </svg>
      {onSelectNode && <p className="n-ws-hint">{s.diagramNodeHint}</p>}
    </div>
  );
}
