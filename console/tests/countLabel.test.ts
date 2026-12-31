import { describe, expect, it } from 'vitest';
import { countLabel } from '../src/i18n/en';

describe('English counts', () => {
  it('uses the singular only for one and formats large numbers', () => {
    expect(countLabel(1, 'model')).toBe('1 model');
    expect(countLabel(2, 'entry', 'entries')).toBe('2 entries');
    expect(countLabel(1500, 'token')).toBe('1,500 tokens');
    expect(countLabel(0, 'task')).toBe('0 tasks');
    expect(countLabel(undefined, 'step')).toBe('0 steps');
  });
});
