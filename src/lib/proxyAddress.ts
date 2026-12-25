/** Whether the engine will accept this as the settings proxy: host:port or http(s)://host:port. */
export function isProxyAddress(value: string): boolean {
  const text = value.trim();
  const match = /^(?:https?:\/\/)?(?:[^\s/@]+@)?(\[[\da-f:.]+\]|[^\s/:@[\]]+):(\d{1,5})\/?$/i.exec(text);
  const port = Number(match?.[2]);
  return match !== null && port >= 1 && port <= 65535;
}
