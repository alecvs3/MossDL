export type FolderChoice =
  | { status: "kept" }
  | { status: "saved"; folder: string }
  | { status: "unusable"; reason: string };

/**
 * Asks for a folder, checks it, then saves it. Cancelling or picking the current
 * folder saves nothing, and a folder that fails the check is never saved.
 */
export async function chooseDownloadFolder({ current, pick, validate, save }: {
  current: string;
  pick: () => Promise<string | null>;
  validate: (folder: string) => Promise<{ valid: boolean; error?: string }>;
  save: (folder: string) => Promise<void>;
}): Promise<FolderChoice> {
  try {
    const folder = await pick();
    if (!folder || folder === current) return { status: "kept" };
    const check = await validate(folder);
    if (!check.valid) return { status: "unusable", reason: check.error ?? "" };
    await save(folder);
    return { status: "saved", folder };
  } catch (error) {
    return { status: "unusable", reason: error instanceof Error ? error.message : String(error) };
  }
}
