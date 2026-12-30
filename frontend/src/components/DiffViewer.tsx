import { useMemo, useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import { highlightCodeLine } from "../utils/highlight";

interface ParsedDiffLine {
  kind: "add" | "del" | "ctx";
  oldLine: number | null;
  newLine: number | null;
  prefix: string;
  content: string;
}

interface ParsedHunk {
  header: string;
  lines: ParsedDiffLine[];
  additions: number;
  deletions: number;
}

interface DiffViewerProps {
  diff: string;
  filePath?: string;
  wrapLines?: boolean;
  defaultCollapsed?: boolean;
}

const HUNK_HEADER_RE = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/;

function parseDiffHunks(diff: string): { meta: string[]; hunks: ParsedHunk[] } {
  const rawLines = diff.replace(/\n$/, "").split("\n");
  const meta: string[] = [];
  const hunks: ParsedHunk[] = [];
  let current: ParsedHunk | null = null;
  let oldNum = 0;
  let newNum = 0;

  for (const line of rawLines) {
    const match = HUNK_HEADER_RE.exec(line);
    if (match) {
      oldNum = Number.parseInt(match[1], 10);
      newNum = Number.parseInt(match[2], 10);
      current = {
        header: line,
        lines: [],
        additions: 0,
        deletions: 0,
      };
      hunks.push(current);
      continue;
    }

    if (!current) {
      if (line.trim()) meta.push(line);
      continue;
    }

    if (line.startsWith("+")) {
      current.lines.push({
        kind: "add",
        oldLine: null,
        newLine: newNum++,
        prefix: "+",
        content: line.slice(1),
      });
      current.additions += 1;
    } else if (line.startsWith("-")) {
      current.lines.push({
        kind: "del",
        oldLine: oldNum++,
        newLine: null,
        prefix: "-",
        content: line.slice(1),
      });
      current.deletions += 1;
    } else if (line.startsWith("\\")) {
      current.lines.push({
        kind: "ctx",
        oldLine: null,
        newLine: null,
        prefix: " ",
        content: line,
      });
    } else {
      current.lines.push({
        kind: "ctx",
        oldLine: oldNum++,
        newLine: newNum++,
        prefix: " ",
        content: line.startsWith(" ") ? line.slice(1) : line,
      });
    }
  }

  return { meta, hunks };
}

export function DiffViewer({
  diff,
  filePath,
  wrapLines = false,
  defaultCollapsed = false,
}: DiffViewerProps) {
  const parsed = useMemo(() => parseDiffHunks(diff), [diff]);
  const [collapsedMap, setCollapsedMap] = useState<Record<number, boolean>>({});

  const isCollapsed = (idx: number) =>
    idx in collapsedMap ? collapsedMap[idx] : defaultCollapsed;

  const toggleHunk = (idx: number) => {
    setCollapsedMap((prev) => ({
      ...prev,
      [idx]: !(idx in prev ? prev[idx] : defaultCollapsed),
    }));
  };

  if (parsed.hunks.length === 0) {
    return (
      <div className="diff-scroll">
        <pre className={`diff-pre ${wrapLines ? "diff-wrap" : ""}`}>
          {parsed.meta.length > 0 ? (
            parsed.meta.map((line, i) => (
              <div key={i} className="diff-line diff-meta">
                {line}
              </div>
            ))
          ) : (
            <div className="diff-line diff-meta">(diff empty)</div>
          )}
        </pre>
      </div>
    );
  }

  return (
    <div className={`diff-viewer ${wrapLines ? "diff-wrap" : ""}`}>
      {parsed.hunks.map((hunk, hIdx) => {
        const collapsed = isCollapsed(hIdx);
        return (
          <div key={hIdx} className="diff-hunk-block">
            <button
              type="button"
              className="diff-hunk-header"
              onClick={() => toggleHunk(hIdx)}
              aria-expanded={!collapsed}
            >
              {collapsed ? <ChevronRight size={13} /> : <ChevronDown size={13} />}
              <span className="diff-hunk-range">{hunk.header}</span>
              <span className="diff-hunk-stats">
                <span className="stat-add">+{hunk.additions}</span>{" "}
                <span className="stat-del">-{hunk.deletions}</span>
              </span>
            </button>

            {!collapsed && (
              <div className="diff-scroll">
                <div className="diff-table">
                  {hunk.lines.map((ln, lIdx) => (
                    <div key={lIdx} className={`diff-row diff-${ln.kind}`}>
                      <span className="diff-gutter">
                        {ln.oldLine ?? ""}
                      </span>
                      <span className="diff-gutter">
                        {ln.newLine ?? ""}
                      </span>
                      <span className="diff-prefix">{ln.prefix}</span>
                      <span
                        className="diff-code hljs"
                        dangerouslySetInnerHTML={{
                          __html: highlightCodeLine(ln.content, filePath),
                        }}
                      />
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
