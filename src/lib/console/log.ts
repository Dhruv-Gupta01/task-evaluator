// Splits a stored log into foldable sections. Trial logs use "=== NAME ===" lines;
// the model stages store JSON, which gets one section per top-level key.

export interface LogSection {
  title: string;
  lines: string[];
  start: number; // line number of the first line
}

export const ERROR_LINE = /(Traceback|Error\b|Exception|\bFAIL(ED)?\b|\bfailed:|exit code [1-9])/;

function readable(raw: string): string {
  const first = raw.trimStart()[0];
  if (first !== "{" && first !== "[") return raw;
  let data: unknown;
  try {
    data = JSON.parse(raw);
  } catch {
    return raw;
  }
  if (Array.isArray(data) || typeof data !== "object" || data === null) {
    return JSON.stringify(data, null, 2);
  }
  return Object.entries(data)
    .map(([key, value]) => {
      const body = typeof value === "string" ? value : JSON.stringify(value, null, 2);
      return `=== ${key.replace(/_/g, " ")} ===\n${body}`;
    })
    .join("\n");
}

export function logSections(raw: string): LogSection[] {
  const sections: { title: string; lines: string[] }[] = [{ title: "Setup", lines: [] }];
  for (const line of readable(raw).split("\n")) {
    const header = line.match(/^=== (.+?) ===\s*$/);
    if (header) sections.push({ title: header[1], lines: [] });
    else sections[sections.length - 1].lines.push(line);
  }
  let next = 1;
  return sections
    .filter((s) => s.lines.some((l) => l.trim()))
    .map((s) => {
      const section = { ...s, start: next };
      next += s.lines.length;
      return section;
    });
}
