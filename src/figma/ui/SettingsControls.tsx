import React from "react";

export function Toggle({
  on,
  onToggle,
  disabled = false,
  label,
}: {
  on: boolean;
  onToggle: () => void;
  disabled?: boolean;
  /** Names the switch when no visible row label does. */
  label?: string;
}) {
  return (
    <button
      type="button"
      aria-label={label}
      onClick={disabled ? undefined : onToggle}
      role="switch"
      aria-checked={on}
      className={`win-toggle ${on ? "on" : ""}`}
      style={{
        background: on
          ? disabled
            ? "rgba(0,120,212,0.4)"
            : "var(--accent)"
          : "var(--surface-12)",
        opacity: disabled ? 0.45 : 1,
        cursor: disabled ? "not-allowed" : "pointer",
      }}
    />
  );
}

export function SettingRow({
  label,
  settingId,
  sub,
  children,
  indent = false,
}: {
  label: string;
  /** Stable English/canonical anchor for Settings Search scrolling across locales. */
  settingId?: string;
  sub?: string;
  children: React.ReactNode;
  indent?: boolean;
}) {
  return (
    <div
      data-setting={settingId ?? label}
      className="flex items-center justify-between py-2.5"
      style={{
        borderBottom: "1px solid var(--line-05)",
        paddingInlineStart: indent ? "12px" : 0,
      }}
    >
      <div className="min-w-0 flex-1">
        <p style={{ fontSize: "11.5px", fontWeight: 500, color: "var(--ink-80)" }}>
          {label}
        </p>
        {sub && (
          <p
            style={{
              fontSize: "10.5px",
              color: "var(--ink-45)",
              marginTop: "1px",
              lineHeight: 1.4,
            }}
          >
            {sub}
          </p>
        )}
      </div>
      <div className="ms-6 shrink-0">{children}</div>
    </div>
  );
}

export function SectionLabel({ title }: { title: string }) {
  return (
    <p
      data-setting={title}
      style={{
        fontSize: "10px",
        fontWeight: 700,
        letterSpacing: "0.08em",
        textTransform: "uppercase",
        color: "var(--ink-45)",
        marginTop: "18px",
        marginBottom: "4px",
      }}
    >
      {title}
    </p>
  );
}
