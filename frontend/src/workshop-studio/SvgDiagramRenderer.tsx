import React, { useMemo } from 'react';
import { pick, type Lang } from '../frame/strings';
import { WORKSHOP_STRINGS } from './strings';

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
    // Dotted arrows: -. label .-> or -.->|label| or -.->
    const dottedLabeled = rest.match(/^-\.\s*([^.]+?)\s*\.+-*>/);
    if (dottedLabeled) return { len: dottedLabeled[0].length, label: dottedLabeled[1].trim(), style: 'dotted' };
    const dottedPipe = rest.match(/^-\.+-*>\s*(?:\|([^|]*)\|)?/);
    if (dottedPipe) return { len: dottedPipe[0].length, label: (dottedPipe[1] || '').trim(), style: 'dotted' };
    // Thick arrows: == label ==> or ==>|label| or ==>
    const thickLabeled = rest.match(/^==+\s*([^=]+?)\s*==+>/);
    if (thickLabeled) return { len: thickLabeled[0].length, label: thickLabeled[1].trim(), style: 'thick' };
    const thickPipe = rest.match(/^==+>\s*(?:\|([^|]*)\|)?/);
    if (thickPipe) return { len: thickPipe[0].length, label: (thickPipe[1] || '').trim(), style: 'thick' };
    // Solid arrows: -- label --> or -->|label| or -->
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

export function parseFlowchart(source: string): ParsedDiagram {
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
  const parsed = useMemo(() => parseFlowchart(source), [source]);
  const labelCounts = new Map<string, number>();
  parsed.nodes.forEach((node) => labelCounts.set(node.label, (labelCounts.get(node.label) || 0) + 1));

  const layout = useMemo(() => {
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
  }, [parsed]);

  if (!layout) {
    return <p className="n-ws-empty">{s.diagramEmpty}</p>;
  }

  const markerId = 'n-ws-arrow';

  return (
    <div className="n-ws-diagram" data-diagram-direction={layout.direction}>
      <svg
        className="n-ws-diagram__svg"
        viewBox={`0 0 ${layout.width} ${layout.height}`}
        role={onSelectNode ? 'group' : 'img'}
        aria-label={s.diagramAriaLabel}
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

        {parsed.subgraphs.map((sg) => {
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

        {parsed.edges.map((edge, idx) => {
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

        {parsed.nodes.map((node) => {
          const box = layout.coords.get(node.id);
          if (!box) return null;
          const displayLabel = (labelCounts.get(node.label) || 0) > 1 ? `${node.label} (${node.id})` : node.label;
          const isSelected = selectedNodeId === node.id;
          const hasComment = commentedAnchors?.has(node.id);
          const rx = node.shape === 'round' ? 22 : 4;
          const fill = isSelected ? 'var(--n-emph-wash)' : (node.style?.fill || 'var(--n-sheet)');
          const stroke = isSelected ? 'var(--n-accent)' : (node.style?.stroke || 'var(--n-rule-field)');
          const strokeWidth = isSelected ? '2' : '1.25';
          const cx = box.x + box.w / 2;
          const cy = box.y + box.h / 2;
          const diamondPoints = `${cx},${box.y - 4} ${box.x + box.w + 6},${cy} ${cx},${box.y + box.h + 4} ${box.x - 6},${cy}`;
          return (
            <g
              key={node.id}
              className="n-ws-diagram__node"
              data-node-id={node.id}
              data-node-shape={node.shape}
              role={onSelectNode ? 'button' : undefined}
              tabIndex={onSelectNode ? 0 : undefined}
              aria-label={onSelectNode ? displayLabel : undefined}
              aria-pressed={onSelectNode ? isSelected : undefined}
              onClick={() => onSelectNode?.(node.id, node.label)}
              onKeyDown={(event) => {
                if (onSelectNode && (event.key === 'Enter' || event.key === ' ')) {
                  event.preventDefault();
                  onSelectNode(node.id, node.label);
                }
              }}
              style={{ cursor: onSelectNode ? 'pointer' : 'default' }}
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
