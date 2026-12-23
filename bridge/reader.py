"""Parse once for navigation and use source slices for Feishu Markdown."""

import re
from dataclasses import dataclass

from markdown_it import MarkdownIt


def _display_math(state, start, end, silent):
    # Protect multiline formulas even when they contain blank lines or headings.
    if state.getLines(start, start + 1, 0, False).strip() != "$$":
        return False
    for i in range(start + 1, end):
        if state.getLines(i, i + 1, 0, False).strip() == "$$":
            if not silent:
                state.push("display_math", "math", 0).map = [start, i + 1]
                state.line = i + 1
            return True
    return False


_parser = MarkdownIt("commonmark").enable("table")
_parser.block.ruler.before(
    "fence", "display_math", _display_math, {"alt": ["paragraph"]}
)


@dataclass(frozen=True)
class Block:
    text: str
    level: int = 0
    caption: str = ""
    fence: str = ""


@dataclass(frozen=True)
class Outline:
    title: str
    preview: str
    sections: list[tuple[str, str]]
    preamble: str

    @property
    def full_text(self):
        return self.preamble + "".join(text for _, text in self.sections)


def _vertical_table(tokens, start, original):
    rows = []
    for i in range(start + 1, len(tokens)):
        t = tokens[i]
        if t.type == "table_close":
            break
        if t.type == "tr_open":
            rows.append([])
        elif t.type == "inline":
            rows[-1].append(t.content)
    labels = rows[0]
    if len(labels) < 3 or len(rows) < 2 or not all(labels):
        return original
    # Do not discard extra cells in malformed tables or amplify huge headers.
    if any(
        len(re.split(r"(?<!\\)\|", line.strip().strip("|"))) != len(labels)
        for line in original.strip().splitlines()[2:]
    ):
        return original
    if sum(map(len, labels)) * len(rows) > 4 * len(original):
        return original
    return (
        "\n\n".join(
            "\n".join(
                [f"**{labels[0]}** · {row[0]}"]
                + [f"- **{key}**  {value}" for key, value in zip(labels[1:], row[1:])]
            )
            for row in rows[1:]
        )
        + "\n\n"
    )


def _plain(inline):
    return " ".join(
        "".join(
            t.content
            for t in inline.children or []
            if t.type in ("text", "code_inline", "softbreak")
        ).split()
    )


def blocks(text, mobile=True):
    text = re.sub(
        r"<at\b[^>]*>.*?</at>", "[提及已隐藏]", text, flags=re.IGNORECASE | re.DOTALL
    )
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    lines = [line + "\n" for line in lines[:-1]] + lines[-1:]
    tokens = _parser.parse(text)
    result = []
    offset = 0
    for i, t in enumerate(tokens):
        if t.level or t.nesting < 0 or not t.map:
            continue
        start, end = t.map
        if start > offset:
            result.append(Block("".join(lines[offset:start])))
        raw = "".join(lines[start:end])
        if mobile and t.type == "table_open":
            raw = _vertical_table(tokens, i, raw)
        level = int(t.tag[1]) if t.type == "heading_open" else 0
        caption = _plain(tokens[i + 1]) if level or t.type == "paragraph_open" else ""
        result.append(Block(raw, level, caption, t.markup if t.type == "fence" else ""))
        offset = end
    if offset < len(lines):
        result.append(Block("".join(lines[offset:])))
    return result


def outline(text, *, force=False):
    if not force and len(text.encode()) <= 5500 and text.count("\n") < 90:
        return None
    items = blocks(text, mobile=False)
    headings = [i for i, b in enumerate(items) if b.level and b.caption]
    if len(headings) < 2:
        return None
    top = min(items[i].level for i in headings)
    roots = [i for i in headings if items[i].level == top]
    title = ""
    if len(roots) == 1 and roots[0] == headings[0]:
        title = items[roots[0]].caption
        headings = headings[1:]
        top = min(items[i].level for i in headings)
        roots = [i for i in headings if items[i].level == top]
    if len(roots) < 2:
        return None

    # Expose subsections of large chapters directly, keeping the card compact.
    starts = []
    for start, end in zip(roots, roots[1:] + [len(items)]):
        children = [j for j in range(start + 1, end) if items[j].level == top + 1]
        size = sum(len(b.text.encode()) for b in items[start:end])
        if size > 5000 and len(children) > 1:
            starts.append((start, children[0]))
            starts.extend((j, j) for j in children[1:])
        else:
            starts.append((start, start))
    if len(starts) > 12:
        starts = [(j, j) for j in roots]
    step = (len(starts) + 11) // 12
    starts = starts[::step]
    preamble = "".join(b.text for b in items[: roots[0]])
    sections = []
    for k, (start, heading) in enumerate(starts):
        end = starts[k + 1][0] if k + 1 < len(starts) else len(items)
        body = "".join(b.text for b in items[start:end])
        label = items[heading].caption
        if step > 1:
            label = f"{k * step + 1}–{min((k + 1) * step, len(roots))} · {label}"
        sections.append((label, body))
    previews = [b.caption for b in items if b.caption and not b.level]
    preview = next(
        (p for p in reversed(previews) if p.startswith(("总结", "结论", "TL;DR"))),
        previews[0] if previews else "",
    )
    return Outline(title, preview, sections, preamble)


def _pieces(text, limit, *, first_limit=None):
    """Prefer line boundaries, falling back to whole UTF-8 characters."""
    data = text.encode()
    offset = 0
    budget = limit if first_limit is None else first_limit
    while len(data) - offset > budget:
        end = data.rfind(b"\n", offset, offset + budget) + 1
        if end <= offset:
            part = data[offset : offset + budget].decode(errors="ignore")
            end = offset + len(part.encode())
        yield data[offset:end].decode()
        offset = end
        budget = limit
    if offset < len(data):
        yield data[offset:].decode()


def chunks(text, limit=9000, *, mobile=True):
    if limit < 128:
        raise ValueError("Markdown block size is too small")
    items = blocks(text, mobile)
    part = ""
    for i, block in enumerate(items):
        raw = block.text
        size = len(raw.encode())
        remaining = limit - len(part.encode())
        # Keep a heading together with its first block whenever both fit.
        if block.level:
            pair = size
            for j in range(i + 1, len(items)):
                pair += len(items[j].text.encode())
                if items[j].text.strip():
                    break
            if remaining < pair <= limit and part.strip():
                yield part
                part, remaining = "", limit
        if size <= remaining:
            part += raw
            continue
        if size <= limit:
            if part.strip():
                yield part
            part = raw
            continue
        # Only split a fenced block if the entire block exceeds one post.
        opening, _, body = raw.partition("\n")
        marker = block.fence
        if marker and len((opening + "\n\n" + marker).encode()) <= limit - 8:
            closing = re.search(
                r"(?m)^ {0,3}"
                + re.escape(marker[0])
                + "{"
                + str(len(marker))
                + r",}[ \t]*\n?\Z",
                body,
            )
            if closing:
                body = body[: closing.start()]
            wrapper = len((opening + "\n\n" + marker).encode())
            first_line = body.partition("\n")[0]
            if remaining < wrapper + max(8, len(first_line.encode()) + 1):
                if part.strip():
                    yield part
                part = ""
            if not body:
                part += opening + "\n" + marker
            # Encode the entire block once. Only its first piece can share
            # space with a preceding heading or paragraph.
            capacity = limit - wrapper
            for piece_index, piece in enumerate(
                _pieces(body, capacity, first_limit=capacity - len(part.encode()))
            ):
                if piece_index:
                    yield part
                    part = ""
                part += (
                    opening
                    + "\n"
                    + piece
                    + ("" if piece.endswith("\n") else "\n")
                    + marker
                )
            if raw.endswith("\n") and len(part.encode()) < limit:
                part += "\n"
        else:
            if part.strip():
                yield part
            *pieces, part = _pieces(raw, limit)
            yield from pieces
    if part.strip():
        yield part
