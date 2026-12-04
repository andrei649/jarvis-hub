import React from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { DataChartLens, parseDataset } from '../workshop-studio/DataChartLens';

describe('Workshop worksheet calculations', () => {
  const csv = 'Region,Units,Price [EUR],Total [EUR]\n"North, retail",7,9,=B2*C2\nSouth,4,11,=B3*C3\nTotal,,,=SUM(D2:D3)';
  it('recomputes the source formulas after a correction, preserving quoted labels, units and locations', () => {
    const view = render(<DataChartLens source={csv} lang="en" />);
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'Total [EUR]' } });
    expect(screen.getByText('A1:D4', { exact: false })).toBeTruthy();
    expect(within(screen.getByRole('img', { name: 'Total [EUR]' })).getByText('107')).toBeTruthy();
    view.rerender(<DataChartLens source={csv.replace('South,4,', 'South,5,')} lang="en" />);
    const chart = within(screen.getByRole('img', { name: 'Total [EUR]' }));
    expect(chart.getByText('55')).toBeTruthy();
    expect(chart.getByText('118')).toBeTruthy();
    expect(chart.queryByText('107')).toBeNull();
    fireEvent.click(screen.getByText('Table'));
    expect(screen.getByText('North, retail')).toBeTruthy();
    expect(screen.getByTitle('D4 =SUM(D2:D3)').textContent).toBe('118');
  });

  it('keeps identifiers as text and exposes missing inputs, invalid references, cycles and division errors', () => {
    const data = parseDataset('Code,Units,Result\n0012,,=B2*2\nA,2,=B3/0\nB,-3,=B4*2\nC,1,=Z1\nD,3,=C6\nE,7,=RUN(B7)\nF,6,=B8*(2+3)')!;
    expect(data.rows.map(r => r.Result)).toEqual(['#VALUE!', '#DIV/0!', -6, '#REF!', '#CYCLE!', '#NAME?', 30]);
    expect(data.rows[0].Code).toBe('0012');
    expect(parseDataset('[{"code":"0012","units":7,"result":"=B2*2"}]')?.rows[0]).toEqual({ code: '0012', units: 7, result: 14 });
  });
});
