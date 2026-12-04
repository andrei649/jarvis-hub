import React, { useMemo } from 'react';
import { pick, type Lang } from '../frame/strings';
import { WORKSHOP_STRINGS } from './strings';

export interface ParsedDiagram {
  direction: 'TD' | 'LR';
  nodes: { id: string; label: string; shape: 'rect' | 'round' | 'diamond' }[];
  edges: { from: string; to: string; label: string }[];
}

function parseNodeToken(raw: string): { id: string; label: string; shape: 'rect' | 'round' | 'diamond' } {
  const token = raw.trim();
  const rectMatch = token.match(/^([A-Za-z0-9_-]+)\[([^\]]+)\]$/);
  if (rectMatch) return { id: rectMatch[1], label: rectMatch[2].trim(), shape: 'rect' };
  const doubleRoundMatch = token.match(/^([A-Za-z0-9_-]+)\(\(([^)]+)\)\)$/);
  if (doubleRoundMatch) return { id: doubleRoundMatch[1], label: doubleRoundMatch[2].trim(), shape: 'round' };
  const roundMatch = token.match(/^([A-Za-z0-9_-]+)\(([^)]+)\)$/);
  if (roundMatch) return { id: roundMatch[1], label: roundMatch[2].trim(), shape: 'round' };
  const diamondMatch = token.match(/^([A-Za-z0-9_-]+)\{([^}]+)\}$/);
  if (diamondMatch) return { id: diamondMatch[1], label: diamondMatch[2].trim(), shape: 'diamond' };
  const bare = token.replace(/[^A-Za-z0-9_-]/g, '') || 'Node';
  return { id: bare, label: token || bare, shape: 'rect' };
}

export function parseFlowchart(source: string): ParsedDiagram {
  const lines = (source || '').split(/\r?\n/).map((l) => l.trim()).filter((l) => l && !l.startsWith('%%'));
  let direction: 'TD' | 'LR' = 'TD';
  const nodeMap = new Map<string, { id: string; label: string; shape: 'rect' | 'round' | 'diamond' }>();
  const edges: { from: string; to: string; label: string }[] = [];

  for (const line of lines) {
    const header = line.match(/^(?:graph|flowchart)\s+(TD|TB|LR)\b/i);
    if (header) {
      direction = header[1].toUpperCase() === 'LR' ? 'LR' : 'TD';
      continue;
    }
    const edgeMatch = line.match(/^(.+?)\s*(?:--+>\s*(?:\|([^|]*)\|)?|--+\s*\|([^|]*)\|\s*--+>)\s*(.+)$/);
    if (edgeMatch) {
      const left = parseNodeToken(edgeMatch[1]);
      const right = parseNodeToken(edgeMatch[4]);
      const edgeLabel = (edgeMatch[2] || edgeMatch[3] || '').trim();
      const prevL = nodeMap.get(left.id);
      if (!prevL || left.label !== left.id) nodeMap.set(left.id, left);
      const prevR = nodeMap.get(right.id);
      if (!prevR || right.label !== right.id) nodeMap.set(right.id, right);
      edges.push({ from: left.id, to: right.id, label: edgeLabel });
      continue;
    }
    if (/^[A-Za-z0-9_-]+[\[\(\{]/.test(line)) {
      const solo = parseNodeToken(line);
      nodeMap.set(solo.id, solo);
    }
  }
  return { direction, nodes: Array.from(nodeMap.values()), edges };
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
    const { nodes, edges, direction } = parsed;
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
    const sortedRanks = Array.from(layers.keys()).sort((a, b) => a - b);
    const nodeW = 184;
    const nodeH = 46;
    const gapMain = direction === 'LR' ? 236 : 96;
    const gapCross = direction === 'LR' ? 76 : 212;
    const pad = 28;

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
        aria-label="Workshop flowchart"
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

        {parsed.edges.map((edge, idx) => {
          const a = layout.coords.get(edge.from);
          const b = layout.coords.get(edge.to);
          if (!a || !b) return null;
          const isLR = layout.direction === 'LR';
          const x1 = isLR ? a.x + a.w : a.x + a.w / 2;
          const y1 = isLR ? a.y + a.h / 2 : a.y + a.h;
          const x2 = isLR ? b.x : b.x + b.w / 2;
          const y2 = isLR ? b.y + b.h / 2 : b.y;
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
                fill="none"
                stroke="var(--n-rule-heavy)"
                strokeWidth="1.5"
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
          const rx = node.shape === 'round' ? 18 : node.shape === 'diamond' ? 8 : 4;
          return (
            <g
              key={node.id}
              className="n-ws-diagram__node"
              data-node-id={node.id}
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
              <rect
                x={box.x}
                y={box.y}
                width={box.w}
                height={box.h}
                rx={rx}
                fill={isSelected ? 'var(--n-emph-wash)' : 'var(--n-sheet)'}
                stroke={isSelected ? 'var(--n-accent)' : 'var(--n-rule-field)'}
                strokeWidth={isSelected ? '2' : '1'}
              />
              <foreignObject x={box.x + 6} y={box.y + box.h / 2 - 10} width={box.w - 12} height={20}>
                <div className="n-ws-diagram__label" title={displayLabel}>{displayLabel}</div>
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
      <div className="n-ws-diagram__hint">{s.diagramNodeHint}</div>
    </div>
  );
}
