import React from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { DataChartLens, parseDataset } from '../workshop-studio/DataChartLens';
import { isSafeFormula } from '../workshop-studio/formula';
import { worksheet } from '../workshop-studio/worksheet';
import vectors from '../../../tests/fixtures/workbook_formula_vectors.json';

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

  it('accepts, refuses and calculates the formulas the hub does', () => {
    expect(vectors.accepted.filter(([text]) => !isSafeFormula(text))).toEqual([]);
    expect(vectors.refused.filter(text => isSafeFormula(text))).toEqual([]);
    const rows = vectors.values.map(([text], at) => [...(vectors.table[at + 1] || ['', '', '', '']), String(text)]);
    const results = worksheet([...vectors.table[0], 'Check'], rows, true)!.rows.map(row => row.Check);
    vectors.values.forEach(([text, expected], at) => {
      if (typeof expected === 'string') expect(results[at], String(text)).toBe(expected);
      else expect(results[at], String(text)).toBeCloseTo(expected as number, 9);
    });
  });

  it('discounts cash flows with powers and ranks companies in the table the owner sees', () => {
    const dcf = parseDataset('Year,Flow,Factor,Value,Rate\n1,110,=1/(1+$E$2)^A2,=B2*C2,0.1\n2,121,=1/(1+$E$2)^A3,=B3*C3,\n'
      + 'Terminal,=B3*1.02/(E2-0.02),=C3,=B4*C4,')!;
    expect(dcf.rows.map(row => row.Value)).toEqual([expect.closeTo(100, 9), expect.closeTo(100, 9), expect.closeTo(1275, 9)]);
    render(<DataChartLens source={'Company,Price,Earnings,Multiple,Rank\nNorth,30,2,=B2/C2,"=RANK(D2,D$2:D$4)"\n'
      + 'South,60,3,=B3/C3,"=RANK(D3,D$2:D$4)"\nEast,48,4,=B4/C4,"=RANK(D4,D$2:D$4)"'} lang="en" />);
    fireEvent.click(screen.getByText('Table'));
    fireEvent.click(screen.getByRole('button', { name: 'Rank' }));
    fireEvent.click(screen.getByRole('button', { name: /Rank/ }));
    expect(screen.getAllByRole('row').slice(1).map(row => within(row).getAllByRole('cell').map(cell => cell.textContent))).toEqual([
      ['South', '60', '3', '20', '1'], ['North', '30', '2', '15', '2'], ['East', '48', '4', '12', '3']]);
  });

  const listings = [
    { title: 'Two rooms by the park', price: '$2,400/mo', location: '12 Example Lane, Northtown', source: 'https://example.com/property/12?unit=2&ref=a,b' },
    { title: 'Studio', price: '$950/mo', location: 'Old Port', source: 'https://example.org/rent/studio-7' },
    { title: 'House, garden', price: '$3,100/mo', location: '4 Hill Road, Unit 3, Southtown', source: 'https://example.net/listings/4#photos' },
  ];
  it.each([
    ['CSV', 'title,price,location,source\n' + listings.map(l => Object.values(l).map(v => `"${v}"`).join(',')).join('\n')],
    ['JSON', JSON.stringify(listings)],
  ])('shows the price, location and source of each of three property listings in its own row (%s)', (_, source) => {
    render(<DataChartLens source={source} lang="en" />);
    fireEvent.click(screen.getByRole('tab', { name: 'Table' }));
    const table = () => screen.getAllByRole('row').map(row =>
      [...within(row).queryAllByRole('columnheader'), ...within(row).queryAllByRole('cell')].map(cell => cell.textContent));
    expect(table()).toEqual([['title', 'price', 'location', 'source'], ...listings.map(l => [l.title, l.price, l.location, l.source])]);
    // Sorting moves whole listings, never one field into another's row.
    fireEvent.click(screen.getByRole('button', { name: 'location' }));
    expect(table().slice(1)).toEqual([listings[1], listings[2], listings[0]].map(l => [l.title, l.price, l.location, l.source]));
  });

  it('shows an error for another sheet, which one table does not have', () => {
    expect(parseDataset('Item,Value\nA,=Income!B2')!.rows[0].Value).toBe('#REF!');
  });
});
