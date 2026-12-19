import type { SettingsTab } from "../api";
import rawSchema from "../../engine/settings_schema.json" with { type: "json" };

export type SettingType = "boolean" | "number" | "string";
export type SettingDefinition = {
  tab: SettingsTab;
  key: string;
  type: SettingType;
  min?: number;
  max?: number;
  enum?: readonly string[];
  capability?: string;
};

type RawField = {
  type: SettingType;
  default: boolean | number | string;
  min?: number;
  max?: number;
  enum?: string[];
  capability?: string;
};

const definitions: SettingDefinition[] = Object.entries(
  rawSchema.sections as Record<string, Record<string, RawField>>,
).flatMap(([tab, fields]) =>
  Object.entries(fields).map(([key, spec]) => ({
    tab: tab as SettingsTab,
    key,
    type: spec.type,
    ...(spec.min !== undefined ? { min: spec.min } : {}),
    ...(spec.max !== undefined ? { max: spec.max } : {}),
    ...(spec.enum !== undefined ? { enum: spec.enum } : {}),
    ...(spec.capability !== undefined ? { capability: spec.capability } : {}),
  })),
);

export function allSettingDefinitions(): readonly SettingDefinition[] {
  return definitions;
}

export function settingDefinition(tab: SettingsTab, key: string): SettingDefinition | undefined {
  return definitions.find((definition) => definition.tab === tab && definition.key === key);
}

export function validateSetting(definition: SettingDefinition, value: unknown): { ok: boolean; reason?: string } {
  if (definition.type === "boolean") return typeof value === "boolean" ? { ok: true } : { ok: false, reason: "Expected true or false" };
  if (definition.type === "string") {
    if (typeof value !== "string") return { ok: false, reason: "Expected text" };
    if (definition.enum && !definition.enum.includes(value)) {
      return { ok: false, reason: `Must be one of ${definition.enum.join(", ")}` };
    }
    return { ok: true };
  }
  const numeric = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(numeric)) return { ok: false, reason: "Expected a number" };
  if (definition.min !== undefined && numeric < definition.min) return { ok: false, reason: `Must be at least ${definition.min}` };
  if (definition.max !== undefined && numeric > definition.max) return { ok: false, reason: `Must be at most ${definition.max}` };
  return { ok: true };
}
