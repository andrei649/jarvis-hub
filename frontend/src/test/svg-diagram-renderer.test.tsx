import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { parseFlowchart, SvgDiagramRenderer } from '../workshop-studio/SvgDiagramRenderer';

const before = 'graph TD\n A1[Reviewer One pending]\n A2[Reviewer Two pending]\n Z[Independent check unchanged]\n A1 --> A2\n A2 --> Z\n';
// Exact selected-line replacement returned by the real local model in the WP18 fixture.
const after = before.replace(' A2[Reviewer Two pending]', 'A2((Reviewer Two Approved))');

describe('SVG diagram node identity', () => {
  it('keeps the selected ID after a double-parenthesis Mermaid replacement', () => {
    const parsed = parseFlowchart(after);
    expect(parsed.nodes.map(node => node.id)).toEqual(['A1', 'A2', 'Z']);
    expect(parsed.nodes.map(node => node.label)).toEqual([
      'Reviewer One pending', 'Reviewer Two Approved', 'Independent check unchanged',
    ]);
    expect(parsed.edges.map(edge => [edge.from, edge.to])).toEqual([['A1', 'A2'], ['A2', 'Z']]);

    const onSelectNode = vi.fn();
    const view = render(<SvgDiagramRenderer source={before} lang="en" onSelectNode={onSelectNode} />);
    fireEvent.click(screen.getByText('Reviewer Two pending'));
    expect(onSelectNode).toHaveBeenLastCalledWith('A2', 'Reviewer Two pending');

    view.rerender(<SvgDiagramRenderer source={after} lang="en" selectedNodeId="A2" onSelectNode={onSelectNode} />);
    const rendered = Array.from(view.container.querySelectorAll('[data-node-id]'));
    expect(rendered.map(node => node.getAttribute('data-node-id'))).toEqual(['A1', 'A2', 'Z']);
    const longNode = screen.getByRole('button', { name: 'Independent check unchanged' });
    expect(longNode.textContent).toBe('Independent check unchanged');
    const selected = screen.getByRole('button', { name: 'Reviewer Two Approved' });
    fireEvent.click(selected);
    fireEvent.keyDown(selected, { key: 'Enter' });
    expect(onSelectNode).toHaveBeenLastCalledWith('A2', 'Reviewer Two Approved');
    expect(onSelectNode).toHaveBeenCalledTimes(3);
  });

  it('retains rectangular, single-round and diamond node syntax', () => {
    const parsed = parseFlowchart('flowchart LR\n A[Rect] --> B(Round)\n B --> C{Decision}\n');
    expect(parsed.nodes.map(node => [node.id, node.label, node.shape])).toEqual([
      ['A', 'Rect', 'rect'], ['B', 'Round', 'round'], ['C', 'Decision', 'diamond'],
    ]);
  });

  it('distinguishes duplicate labels visibly and by accessible name without changing the selected label or ID', () => {
    const onSelectNode = vi.fn();
    const source = 'graph TD\n A[Draft] --> B[Review]\n B --> C[Publish]\n A --> D[Review]';
    const view = render(<SvgDiagramRenderer source={source} lang="en" onSelectNode={onSelectNode} />);
    expect(screen.getByRole('button', { name: 'Draft' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Publish' })).toBeTruthy();
    const b = screen.getByRole('button', { name: 'Review (B)' });
    const d = screen.getByRole('button', { name: 'Review (D)' });
    expect(b.textContent).toBe('Review (B)');
    expect(d.textContent).toBe('Review (D)');
    expect(screen.getByText(/precise revision/)).toBeTruthy();
    fireEvent.click(b);
    fireEvent.keyDown(d, { key: 'Enter' });
    fireEvent.keyDown(b, { key: ' ' });
    expect(onSelectNode.mock.calls).toEqual([['B', 'Review'], ['D', 'Review'], ['B', 'Review']]);
    view.rerender(<SvgDiagramRenderer source={source} lang="ro" onSelectNode={onSelectNode} />);
    expect(screen.getByRole('button', { name: 'Review (B)' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Review (D)' })).toBeTruthy();
    expect(screen.getByText(/revizie precisă/)).toBeTruthy();
  });

  it('parses chained edges, quoted parens, subgraphs, arrow styles, sanitized colors, diamond polygons and localized aria-label', () => {
    const source = [
      'flowchart LR;',
      '  classDef warn fill:#fef3c7,stroke:#d97706;',
      '  classDef bad fill:url(javascript:alert(1)),stroke:expression(x);',
      '  subgraph Pipeline ["Release Flow"]',
      '    A[Start] --> B["Wait (5s)"]:::warn -.->|retry| C{Done?} ==> D([Ship]):::bad;',
      '  end',
      '  style C fill:#dcfce7,stroke:#16a34a;',
    ].join('\n');
    const parsed = parseFlowchart(source);
    expect(parsed.direction).toBe('LR');
    expect(parsed.subgraphs).toEqual([{ id: 'Pipeline', title: 'Release Flow', nodeIds: ['A', 'B', 'C', 'D'] }]);
    expect(parsed.nodes.map(n => [n.id, n.label, n.shape, n.style?.fill ?? null, n.style?.stroke ?? null])).toEqual([
      ['A', 'Start', 'rect', null, null],
      ['B', 'Wait (5s)', 'rect', '#fef3c7', '#d97706'],
      ['C', 'Done?', 'diamond', '#dcfce7', '#16a34a'],
      ['D', 'Ship', 'round', null, null],
    ]);
    expect(parsed.edges).toEqual([
      { from: 'A', to: 'B', label: '', style: 'solid' },
      { from: 'B', to: 'C', label: 'retry', style: 'dotted' },
      { from: 'C', to: 'D', label: '', style: 'thick' },
    ]);

    const view = render(<SvgDiagramRenderer source={source} lang="ro" />);
    expect(screen.getByRole('img', { name: 'Diagramă de flux Atelier' })).toBeTruthy();
    expect(view.container.querySelector('[data-subgraph-id="Pipeline"]')?.textContent).toContain('Release Flow');
    const diamondPolygon = view.container.querySelector('[data-node-id="C"] polygon');
    expect(diamondPolygon).toBeTruthy();
    expect(diamondPolygon?.getAttribute('fill')).toBe('#dcfce7');
    expect(view.container.querySelector('[data-edge-style="dotted"]')?.getAttribute('stroke-dasharray')).toBe('5 4');
    expect(view.container.querySelector('[data-edge-style="thick"]')?.getAttribute('stroke-width')).toBe('2.6');
  });
});
