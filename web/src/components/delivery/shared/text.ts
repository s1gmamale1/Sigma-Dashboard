/**
 * Counted nouns.
 *
 * `${n} tasks` reads "1 tasks" at one, which the board column heads, the
 * portfolio cards and the reviews summary all did. English pluralisation is not
 * general, so the irregular plural is a parameter rather than a guess: only the
 * `-s` case is assumed, and a caller that needs "entries" says so.
 */
export function countLabel(count: number, singular: string, plural?: string): string {
  return `${count} ${count === 1 ? singular : (plural ?? `${singular}s`)}`;
}
