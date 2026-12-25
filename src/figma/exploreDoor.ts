// The way from anywhere in the app to Explore with a page to open. The app shell owns the
// page switch and registers it here, so rows and menus need no prop passed down to them.
let open: ((url: string) => void) | null = null;

export function setExploreDoor(door: ((url: string) => void) | null): void {
  open = door;
}

export function openInExplore(url: string): void {
  open?.(url);
}
