// The same request while the first one is still running is the same user action: a double click, or a retry of it.

const running = new Map<string, { key: string; count: number }>();

export async function withActionKey<T>(request: unknown, run: (key: string) => Promise<T>): Promise<T> {
  const name = JSON.stringify(request);
  const action = running.get(name) ?? { key: crypto.randomUUID(), count: 0 };
  action.count += 1;
  running.set(name, action);
  try {
    return await run(action.key);
  } finally {
    action.count -= 1;
    if (!action.count) running.delete(name);
  }
}
