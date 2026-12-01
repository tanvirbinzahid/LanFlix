"""QML brace/paren/bracket balance check with comments+strings stripped."""
import sys


def strip_qml(src: str) -> str:
    src = _strip_block_comments(src)
    lines = []
    for line in src.split("\n"):
        out = []
        i, n = 0, len(line)
        instr = False
        while i < n:
            c = line[i]
            if instr:
                if c == "\\" and i + 1 < n:
                    out.append(line[i:i + 2])
                    i += 2
                    continue
                if c == '"':
                    instr = False
                out.append(c)
            else:
                if c == '"':
                    instr = True
                    out.append(c)
                elif c == "/" and i + 1 < n and line[i + 1] == "/":
                    break
                else:
                    out.append(c)
            i += 1
        lines.append("".join(out))
    return "\n".join(lines)


def _strip_block_comments(src: str) -> str:
    out = []
    i, n = 0, len(src)
    while i < n:
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(src[i])
            i += 1
    return "".join(out)


STR_RE = None


def strip_strings(s: str) -> str:
    res = []
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == '"':
            j = i + 1
            while j < n:
                if s[j] == "\\":
                    j += 2
                    continue
                if s[j] == '"':
                    break
                j += 1
            res.append('""')
            i = j + 1
        else:
            res.append(c)
            i += 1
    return "".join(res)


def main(paths):
    ok = True
    for p in paths:
        s = open(p, encoding="utf-8").read()
        clean = strip_strings(strip_qml(s))
        counts = {ch: (clean.count(op) - clean.count(cl))
                  for op, cl, ch in (("{", "}", "braces"),
                                     ("(", ")", "parens"),
                                     ("[", "]", "brackets"))}
        bad = [v for v in counts.values() if v != 0]
        print(f"{p}: {'OK' if not bad else 'IMBALANCE ' + str(counts)}")
        if bad:
            ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
