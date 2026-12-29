/**
 * Declarations for the W5 delivery visual fixtures.
 *
 * The fixtures are plain `.mjs` (playwright's mock API loads them directly, so
 * they cannot be TypeScript), but the unit suite asserts on them — without a
 * declaration the import is an implicit `any` and `tsc` refuses it. The shape
 * is deliberately loose: the payloads are wire-shaped records keyed by
 * pathname, and the suite narrows what it reads.
 */
export declare const deliveryPayloads: Record<string, unknown>;
export declare const iconPngBase64: string;
