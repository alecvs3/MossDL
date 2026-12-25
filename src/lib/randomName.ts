// Tells a host's generated id from a file name. engine/title_scorer.py holds the same rule;
// tests/random_name_cases.json keeps the two alike.

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
// The ending must survive a rename, or a split archive no longer unpacks: ".part1.rar", ".7z.001", ".r00".
const ENDING = /^(.+?)((?:[._-]part\d+)?(?:\.(?:tar|7z|zip|rar))?\.[a-z0-9]{1,8})$/i;

export function splitEnding(name: string): { stem: string; ending: string } {
  const parted = ENDING.exec(name.trim());
  return parted ? { stem: parted[1], ending: parted[2] } : { stem: name.trim(), ending: "" };
}

/** Whether an ending belongs to one part of a split archive. */
export const isPartEnding = (ending: string): boolean => /[._-]part\d+\.|\.(?:\d{3}|[rz]\d{2,})$/i.test(ending);

/** Strict on purpose: a short code, a version or a date is a name. */
export function isRandomName(name: string): boolean {
  const { stem } = splitEnding(name);
  if (UUID.test(stem)) return true;
  if (/^[0-9a-f]{16,}$/i.test(stem)) return /\d/.test(stem) && /[a-f]/i.test(stem);
  const switches = (stem.match(/[A-Za-z](?=\d)|\d(?=[A-Za-z])/g) ?? []).length;
  return /^[A-Za-z0-9]{20,}$/.test(stem) && /[a-z]/.test(stem) && /[A-Z]/.test(stem) && switches >= 8;
}
