export function isNumberedKickerLine(line: string): boolean {
  if (/\b\d{2} \/ /.test(line) || /\}\s*\/\s*</.test(line)) return true;

  // Expression pairs need a padded number or label cue; plain fractions are data.
  for (const [, left, right] of line.matchAll(/\{([^{}]*)\}\s*\/\s*\{([^{}]*)\}/g)) {
    if (
      /\.padStart\(\s*2\b/.test(left)
      || /\b(?:title|label|name|group|section|heading)\b|\.toUpperCase\s*\(/.test(right)
    ) {
      return true;
    }
  }
  return false;
}
