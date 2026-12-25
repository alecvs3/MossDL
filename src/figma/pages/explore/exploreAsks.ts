// What a site asks for before it sends a file. The engine says it in English (engine/explore_form_dialogs.py).
import type { TFunction } from "i18next";

const DRIVE = /^The site wants access to your Google Drive /;
const FIELD = /^The site asks for “(.+)” before it sends this file\./;

export function reasonText(reason: string, t: TFunction): string {
  if (DRIVE.test(reason)) return t("exploreExt.asksForDrive");
  const field = FIELD.exec(reason)?.[1];
  return field ? t("exploreExt.asksForField", { field }) : reason;
}
