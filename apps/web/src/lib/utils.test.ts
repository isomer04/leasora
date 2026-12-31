import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { formatDate } from './utils';

describe('formatDate', () => {
  const originalTz = process.env.TZ;
  beforeEach(() => {
    process.env.TZ = 'America/Los_Angeles';
  });
  afterEach(() => {
    if (originalTz === undefined) delete process.env.TZ;
    else process.env.TZ = originalTz;
  });

  it('shows a date-only value as written in a US time zone', () => {
    // Proves the zone change took effect, so this test can't pass by accident.
    expect(new Date('2025-01-01').getDate()).toBe(31);
    expect(formatDate('2025-01-01')).toBe('Jan 1, 2025');
  });

  it('shows a full timestamp in local time', () => {
    expect(formatDate('2025-01-01T02:00:00Z')).toBe('Dec 31, 2024');
  });

  it('returns text that is not a date unchanged', () => {
    expect(formatDate('month to month')).toBe('month to month');
  });
});
