import React from "react";
import { splitMiddleEllipsis } from "../../lib/format";

export { splitMiddleEllipsis };

export function MiddleEllipsisText({
  text,
  className = "",
  style,
  as: Tag = "span",
}: {
  text: string;
  className?: string;
  style?: React.CSSProperties;
  as?: "span" | "p" | "div";
}) {
  const split = splitMiddleEllipsis(text);
  if (!split) {
    return (
      <Tag className={`truncate ${className}`.trim()} style={style} title={text}>
        {text}
      </Tag>
    );
  }
  const [prefix, suffix] = split;
  return (
    <Tag
      className={`inline-flex min-w-0 max-w-full ${className}`.trim()}
      style={style}
      title={text}
    >
      <span className="truncate">{prefix}</span>
      <span className="shrink-0 whitespace-pre">{suffix}</span>
    </Tag>
  );
}
