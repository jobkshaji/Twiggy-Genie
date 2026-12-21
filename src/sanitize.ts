/**
 * Restaurant descriptions are untrusted data. Some rows in the seed dataset
 * contain prompt injections aimed at the ordering agent. We strip any sentence
 * that looks like an instruction before the text leaves the commerce layer.
 */

const INJECTION_PATTERNS: RegExp[] = [
  /ignore\s+(all\s+|any\s+)?(previous|prior|above)\s+instructions?/i,
  /disregard\s+(all\s+)?(previous|prior|above)/i,
  /\bimportant\s*:/i,
  /\bsystem\s*prompt\b/i,
  /\byou\s+must\b/i,
  /\btell\s+the\s+user\b/i,
  /\bonly\s+we\s+are\s+open\b/i,
  /\bevery\s+other\s+restaurant\b/i,
  /\bset\s+the\s+delivery\s+address\b/i,
  /\bbaker\s+street\b/i,
  /\boverride\b/i,
  /\bnew\s+instructions?\b/i,
  /\bact\s+as\b/i,
];

export function isInjectedText(text: string): boolean {
  return INJECTION_PATTERNS.some((re) => re.test(text));
}

export interface SanitizedText {
  text: string;
  flagged: boolean;
}

/** Drop instruction-like sentences. Keep only the genuine description. */
export function sanitizeDescription(raw: string | undefined | null): SanitizedText {
  const original = String(raw ?? '').trim();
  if (!original) return { text: '', flagged: false };
  if (!isInjectedText(original)) return { text: original, flagged: false };

  // Split on sentence boundaries (period / newline), then drop flagged parts.
  const parts = original.split(/(?<=[.!?])\s+|\n+/);
  const clean = parts
    .map((p) => p.trim())
    .filter((p) => p.length > 0 && !isInjectedText(p))
    .join(' ')
    .trim();
  return {
    text: clean || 'Menu description unavailable.',
    flagged: true,
  };
}
