/** Where a click fell, as a share of the picture, so its size on screen does not matter to the engine. */
export function clickShare(
  at: { clientX: number; clientY: number },
  picture: { left: number; top: number; width: number; height: number },
): { x: number; y: number } | null {
  if (!(picture.width > 0 && picture.height > 0)) return null;
  const x = (at.clientX - picture.left) / picture.width;
  const y = (at.clientY - picture.top) / picture.height;
  return x >= 0 && x <= 1 && y >= 0 && y <= 1 ? { x, y } : null;
}
