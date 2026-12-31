import { twMerge } from 'tailwind-merge';

export function cn(...inputs: Array<string | undefined | null | false | 0>): string {
  const filtered = inputs.filter((input): input is string => typeof input === 'string' && input.length > 0);
  return twMerge(filtered);
}

/**
 * Format an ISO date for display. `new Date('2025-01-01')` means midnight UTC,
 * which is still Dec 31 in US time zones, so a date without a time is shown in UTC.
 */
export function formatDate(iso: string): string {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    timeZone: /^\d{4}-\d{2}-\d{2}$/.test(iso) ? 'UTC' : undefined,
  });
}
