"""One-shot fixup part 2: undo the partial shift, then shift the full body.

Current state: lines 321..419 (1-indexed) got +4 spaces; the rest of the
contentCol body is untouched.  Plan:
  1. strip 4 leading spaces from lines 321..419 (restore original)
  2. find contentCol's closing brace = the second-to-last `        }`
     before the final `    }` / `}` tail, then shift [start, close] by +4
"""
P = "M:/PLEX/app/qml/OverviewPage.qml"
lines = open(P, encoding="utf-8").read().split("\n")

# 1. undo partial shift (lines 321..419, 1-indexed inclusive)
for i in range(320, 419):
    if lines[i].startswith("    "):
        lines[i] = lines[i][4:]

# 2. locate markers on the restored file
start = None
for i, ln in enumerate(lines):
    if ln == "            spacing: 12":
        start = i + 1
        break
assert start is not None, "contentCol spacing marker not found"

# tail: `}` (Page), `    }` (Flickable), `        }` (contentCol),
# possibly followed by trailing blank line(s) from the final newline.
while lines and lines[-1] == "":
    lines.pop()
assert lines[-1] == "}", f"unexpected tail: {lines[-1]!r}"
assert lines[-2] == "    }", f"unexpected tail: {lines[-2]!r}"
close = len(lines) - 3
assert lines[close].strip() == "}", f"unexpected contentCol close: {lines[close]!r}"

for i in range(start, close):
    if lines[i].strip():
        lines[i] = "    " + lines[i]

open(P, "w", encoding="utf-8", newline="\n").write("\n".join(lines))
print(f"shifted {start + 1}..{close}; contentCol close now at 12 spaces")
