import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { StatusStrip, turnOutcome } from '../turn-outcome';

describe('H405: an answer over code whose checks did not all pass', () => {
  it('names the check that fails and how it ended', () => {
    render(<StatusStrip outcome={turnOutcome({ verification: { status: 'failed', check: 'pytest', exit_code: 1 } })} />);
    expect(screen.getByRole('note', { name: 'Code verification' }).textContent).toBe(
      'Code changed in this conversation is not checked: this check fails: pytest (exit 1)');
  });

  it('says that nothing ran, without a check to name', () => {
    render(<StatusStrip outcome={turnOutcome({ verification: { status: 'unverified' } })} />);
    expect(screen.getByRole('note', { name: 'Code verification' }).textContent).toBe(
      'Code changed in this conversation is not checked: no check of it ran since');
  });

  it.each([undefined, null, 'failed', { status: 'passed' }, { status: 'toString' }, { check: 'pytest' }])(
    'shows nothing for %j', (verification) => {
      expect(turnOutcome({ verification })?.verification).toBeUndefined();
    });
});
