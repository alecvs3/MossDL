export function selectRange(order: readonly string[], anchor: string, focus: string): string[] {
  const start = order.indexOf(anchor);
  const end = order.indexOf(focus);
  if (start < 0 || end < 0) return end < 0 ? [] : [focus];
  const from = Math.min(start, end);
  const to = Math.max(start, end);
  return order.slice(from, to + 1);
}

export function toggleSelection(selected: readonly string[], id: string): string[] {
  return selected.includes(id) ? selected.filter((item) => item !== id) : [...selected, id];
}

export function pruneSelection(selected: readonly string[], order: readonly string[]): string[] {
  if (selected.length === 0) return selected as string[];
  const available = new Set(order);
  let allPresent = true;
  for (const id of selected) {
    if (!available.has(id)) {
      allPresent = false;
      break;
    }
  }
  if (allPresent) return selected as string[];
  return selected.filter((id) => available.has(id));
}

/** Active action targets: explicit multi-selection wins, otherwise the focused row if still present. */
export function resolveTargetIds(
  selected: readonly string[],
  focusedId: string | null | undefined,
  availableIds: readonly string[],
): string[] {
  const present = new Set(availableIds);
  const validSelected = selected.filter((id) => present.has(id));
  if (validSelected.length > 0) return validSelected;
  return focusedId && present.has(focusedId) ? [focusedId] : [];
}
