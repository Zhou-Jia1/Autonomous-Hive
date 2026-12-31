export function countLabel(amount: number | null | undefined, singular: string, plural = singular + 's'): string {
  const n = amount ?? 0;
  return `${n.toLocaleString('en-US')} ${n === 1 ? singular : plural}`;
}
