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

/**
 * A write target's name where the target is a row *inside* the record the screen
 * is of — "Academy Platform — Anna Karimova".
 *
 * `WriteTarget.key` cannot always hold that row: a member's role change, a
 * milestone card's Close, a board card's move and an add-member press are each
 * submitted straight from the row, with nothing on the screen selecting it for
 * the key to name. The label can, because it is resolved as the request goes
 * out — and it has to, or the one notice the person ever sees for such a press
 * names the project and leaves out the thing they actually changed.
 *
 * One helper rather than a template string per surface, so several failures
 * waiting together read as one voice.
 */
export function rowLabel(record: string, row: string): string {
  return `${record} — ${row}`;
}
