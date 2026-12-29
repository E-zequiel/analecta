"""YAML frontmatter builder — M4 pipeline."""

import importlib.metadata
import re
from collections.abc import Collection, Mapping
from typing import Any

import yaml
from yaml.constructor import ConstructorError

from analecta.extraction.core import ExtractedContent


class FrontmatterSyntaxError(ValueError):
    """Frontmatter text that cannot be parsed as YAML.

    Detectable OKF §4 violations (local custom YAML tags) are tolerated
    and normalized instead of raising; this error is reserved for genuine
    syntax errors and documents that parse to a non-mapping, which callers
    treat as a no-op (or a fatal rewrite error, depending on the path).
    """


class _TagTolerantLoader(yaml.SafeLoader):
    """SafeLoader resolving local custom tags (``!tag``) to ``None`` (S23)."""


def _drop_local_tag(_loader: object, _suffix: str, _node: object) -> None:
    """Ignore a locally tagged value (local tags are stripped earlier)."""
    return None


_TagTolerantLoader.add_multi_constructor("!", _drop_local_tag)


def generator_actor() -> str:
    """Return the OKF actor convention id for this pipeline version."""
    try:
        version = importlib.metadata.version("analecta")
    except importlib.metadata.PackageNotFoundError:  # pragma: no cover - dev tree
        version = "dev"
    return f"analecta/{version}"


FM_BLOCK = re.compile(r"^(---\n)([\s\S]*?)(\n---\n)", re.MULTILINE)


def parse_frontmatter(text: str) -> dict[str, object] | None:
    """Parse the YAML frontmatter of *text* into a dict.

    Args:
        text: Raw Markdown text with (or without) a frontmatter block.

    Returns:
        The frontmatter mapping, or ``None`` when there is no
        ``FM_BLOCK`` match, the YAML does not parse, or the parsed
        document is not a dict. Callers decide whether the parsed shape
        qualifies (e.g. type or ``status`` inspection).
    """
    m = FM_BLOCK.match(text)
    if not m:
        return None
    try:
        data: object = yaml.safe_load(m.group(2))
    except yaml.YAMLError:
        return None
    if not isinstance(data, dict):
        return None
    return data


def _parse_yaml_lenient(raw: str) -> object:
    """Parse raw YAML tolerating local custom tags (dropped to ``None``).

    Raises:
        FrontmatterSyntaxError: On a genuine syntax error.
    """
    try:
        return yaml.safe_load(raw)
    except ConstructorError:
        try:
            return yaml.load(raw, Loader=_TagTolerantLoader)
        except yaml.YAMLError as exc:
            raise FrontmatterSyntaxError(str(exc)) from exc
    except yaml.YAMLError as exc:
        raise FrontmatterSyntaxError(str(exc)) from exc


def _local_tag_spans(raw: str) -> dict[int, list[tuple[int, int]]]:
    """Map line index to spans of local ``!tag`` tokens.

    The spans let the merge strip them (S23 normalization). Standard
    ``!!`` tags and named-handle tags are not touched.
    """
    spans: dict[int, list[tuple[int, int]]] = {}
    try:
        tokens = list(yaml.scan(raw))
    except yaml.YAMLError:
        return spans  # a parse error surfaces through the parse step
    for token in tokens:
        if not isinstance(token, yaml.TagToken):
            continue
        handle, _suffix = token.value
        if handle != "!":
            continue
        if token.start_mark.line != token.end_mark.line:
            continue
        spans.setdefault(token.start_mark.line, []).append(
            (token.start_mark.column, token.end_mark.column)
        )
    return spans


def _strip_local_tags(raw: str) -> str:
    """Drop local custom YAML tag tokens from *raw*, line-by-line."""
    spans = _local_tag_spans(raw)
    if not spans:
        return raw
    lines = raw.split("\n")
    for idx, line_spans in spans.items():
        line = lines[idx]
        for start, end in sorted(line_spans, reverse=True):
            line = line[:start] + line[end:]
        lines[idx] = line
    return "\n".join(lines)


_TOP_KEY_LINE = re.compile(r"^(?P<key>[^\s#\-][^:]*?):(?:\s|$)")


def _starts_token(line: str, index: int) -> bool:
    """Whether the quote at *index* opens a YAML scalar (token start).

    A plain scalar may contain apostrophes mid-word (``Don't Stop``);
    only a quote at the start of a token (line start, or after ``:``,
    ``,``, ``{`` or ``[``) opens a quoted scalar.
    """
    i = index - 1
    while i >= 0 and line[i] in " \t":
        i -= 1
    if i < 0:
        return True
    return line[i] in ":,[{" or (line[i] == "-" and i == 0)


def _advance_flow(
    line: str, depth: int, in_quote: str | None
) -> tuple[int, str | None]:
    """Track flow depth and quote state so flow mappings stay whole.

    A ``#`` that starts a comment (line start, or preceded by blank
    space) ends the line's YAML content: comment text is scanned no
    further, so braces inside a comment cannot shift the flow depth.
    """
    i = 0
    n = len(line)
    while i < n:
        char = line[i]
        if in_quote is not None:
            if char == "\\" and in_quote == '"':
                i += 2
                continue
            if char == in_quote:
                if in_quote == "'" and line[i + 1 : i + 2] == "'":
                    i += 2
                    continue
                in_quote = None
            i += 1
            continue
        if char == "#" and (i == 0 or line[i - 1] in " \t"):
            break  # comment: the rest of the line is text, not YAML
        if char in "'\"" and _starts_token(line, i):
            in_quote = char
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth = max(0, depth - 1)
        i += 1
    return depth, in_quote


def _split_frontmatter_entries(
    raw: str,
) -> tuple[list[tuple[str, list[str]]], list[str]]:
    """Group raw frontmatter text into top-level ``key → lines`` entries.

    A top-level entry starts at a ``key:`` line at flow depth zero (no
    leading whitespace, not a comment, not a block-sequence item) and
    spans its continuation lines: nested block content, ``- item`` list
    items, and multi-line flow collections. Comment and blank lines
    before the first entry form the returned prefix; later blank and
    comment lines attach to the preceding entry. Everything stays
    byte-verbatim, so a segment can be carried through a merge as-is.
    """
    lines = raw.split("\n")
    entries: list[tuple[str, list[str]]] = []
    prefix: list[str] = []
    depth = 0
    in_quote: str | None = None
    for line in lines:
        if depth == 0 and in_quote is None:
            m = _TOP_KEY_LINE.match(line)
            if m:
                entries.append((m.group("key").strip(), [line]))
                depth, in_quote = _advance_flow(line, depth, in_quote)
                continue
        if entries:
            entries[-1][1].append(line)
        else:
            prefix.append(line)
        depth, in_quote = _advance_flow(line, depth, in_quote)
    return entries, prefix


def parse_frontmatter_raw_lenient(raw: str) -> dict[str, Any] | None:
    """Parse raw frontmatter YAML text (without the ``---`` fences).

    Detectable OKF §4 violations are normalized before parsing (S23):
    local custom YAML tags are stripped, and duplicate keys already
    collapse to the last occurrence. Genuine syntax errors are not
    tolerated — callers keep their existing no-op / abort semantics for
    frontmatter that cannot be parsed syntactically.

    Args:
        raw: The YAML text between the frontmatter fences.

    Returns:
        The parsed mapping, or ``None`` when the document is empty.

    Raises:
        FrontmatterSyntaxError: On a genuine syntax error or when the
            document parses to a non-mapping.
    """
    parsed = _parse_yaml_lenient(_strip_local_tags(raw))
    if parsed is None:
        return None
    if not isinstance(parsed, dict):
        raise FrontmatterSyntaxError("frontmatter is not a mapping")
    return parsed


def parse_frontmatter_lenient(text: str) -> dict[str, Any] | None:
    """Parse a full Markdown document's frontmatter, tag-tolerantly.

    Like :func:`parse_frontmatter`, but local custom YAML tags are
    dropped (they are normalized on the next rewrite, S23) instead of
    failing the parse. Genuine syntax errors still yield ``None``, so
    existing no-op semantics on unparseable frontmatter hold.

    Args:
        text: Raw Markdown text with (or without) a frontmatter block.

    Returns:
        The frontmatter mapping, or ``None`` when there is no
        ``FM_BLOCK`` match, the YAML does not parse, or the document is
        not a mapping.
    """
    m = FM_BLOCK.match(text)
    if not m:
        return None
    try:
        return parse_frontmatter_raw_lenient(m.group(2))
    except FrontmatterSyntaxError:
        return None


def _split_is_faithful(
    entries: list[tuple[str, list[str]]], parsed: Mapping[str, Any]
) -> bool:
    """Whether the line split accounts for the parsed top-level mapping.

    The split is faithful when its top-level keys are exactly the keys
    ``yaml.safe_load`` saw. A root flow-style mapping, a layout the
    splitter cannot group, or a split that lost or invented a key all
    count as unfaithful — the merge then falls back to canonical
    re-serialization instead of verbatim carry + append (S23).
    """
    return {key for key, _lines in entries} == set(parsed.keys())


def merge_frontmatter(
    raw: str,
    updates: Mapping[str, Any] | None = None,
    removals: Collection[str] = (),
) -> str:
    """Rewrite *raw* frontmatter text by merging in *updates* (S23).

    The rewrite emits one canonical YAML 1.2 mapping for the keys it
    writes (``yaml.dump`` quotes numeric- or boolean-looking scalars;
    no duplicate keys, no custom tags) while values it did not change
    are carried through as-is — their stored scalar quoting and flow
    style survive verbatim. Foreign content that detectably violates
    OKF §4 is normalized: duplicate keys collapse to one (last
    occurrence wins) and local custom YAML tags are dropped.

    Args:
        raw: The YAML text between the frontmatter fences (no markers).
        updates: Keys to set, emitted canonically (appended last).
        removals: Keys to drop entirely.

    When the line splitter cannot faithfully account for the parsed
    top-level mapping — a root flow-style mapping, or split keys that
    diverge from the parsed keys — the whole mapping is re-serialized
    canonically instead (``yaml.dump`` of the parsed mapping with the
    updates applied and the removals dropped), because verbatim carry
    plus a block-style append after a closed flow mapping would not
    parse.

    Returns:
        The new frontmatter text without the ``---`` markers, ending
        with a single newline (``yaml.dump`` convention, so callers
        append the closing marker directly).

    Raises:
        FrontmatterSyntaxError: On a genuine syntax error or a
            non-mapping document; callers preserve their existing
            no-op / abort semantics in that case.
    """
    updates = dict(updates or {})
    removals = set(removals)
    # Normalize §4 violations up front so segments carried verbatim are
    # already tag-free; line structure is unchanged by the strip.
    stripped = _strip_local_tags(raw)
    parsed = parse_frontmatter_raw_lenient(stripped) or {}
    entries, prefix = _split_frontmatter_entries(stripped)
    if not _split_is_faithful(entries, parsed):
        # Whole-document flow mapping, or a layout the line splitter
        # cannot account for (its keys diverge from the parsed keys):
        # verbatim carry would splice block-style keys after a closed
        # flow mapping — no longer parseable — so re-serialize the
        # parsed mapping canonically with the updates applied and the
        # removals dropped (S23, S28 fallback exception).
        data: dict[str, Any] = dict(parsed)
        for key in removals:
            data.pop(key, None)
        data.update(updates)
        return yaml.dump(data, allow_unicode=True, sort_keys=False) if data else "\n"
    last_index = {key: idx for idx, (key, _lines) in enumerate(entries)}
    out_lines = list(prefix)
    for idx, (key, seg_lines) in enumerate(entries):
        if last_index.get(key) != idx:
            continue  # duplicate key collapses: last occurrence wins
        if key in removals or key in updates:
            continue
        out_lines.extend(seg_lines)
    carried = "\n".join(out_lines)
    if updates:
        dumped = yaml.dump(updates, allow_unicode=True, sort_keys=False).rstrip("\n")
        carried = f"{carried}\n{dumped}" if carried else dumped
    return carried if carried.endswith("\n") else carried + "\n"


def update_linked(
    markdown: str, *, add: str | None = None, remove: str | None = None
) -> str:
    """Add or remove a title from the ``linked`` frontmatter field.

    Creates the field when adding to a file that lacks it. Removes the field
    entirely when the resulting list is empty.

    Args:
        markdown: Raw Markdown text with YAML frontmatter.
        add: Title to append to the linked list (if not already present).
        remove: Title to remove from the linked list (if present).

    Returns:
        Modified Markdown string, or the original if no frontmatter found
        or the linked set did not change. The rewrite merges per S23:
        ``linked`` is emitted canonically, every other frontmatter value
        is carried through as-is.
    """
    m = FM_BLOCK.match(markdown)
    if not m:
        return markdown

    try:
        data: dict[str, Any] = parse_frontmatter_raw_lenient(m.group(2)) or {}
    except FrontmatterSyntaxError:
        return markdown

    linked: list[str] = list(data.get("linked") or [])
    updates: dict[str, Any] = {}
    removals: set[str] = set()

    if add and add not in linked:
        linked.append(add)
    if remove and remove in linked:
        linked.remove(remove)

    if linked:
        updates["linked"] = linked
    elif "linked" in data:
        removals.add("linked")

    if not updates and not removals:
        return markdown

    try:
        new_yaml = merge_frontmatter(m.group(2), updates=updates, removals=removals)
    except FrontmatterSyntaxError:
        return markdown
    return f"---\n{new_yaml}---\n{markdown[m.end() :]}"


def _source_entry(content: ExtractedContent) -> dict[str, object]:
    """Build the OKF ``sources[]`` entry for an extraction.

    ``resource`` is the source URL. ``author`` is the recorded byline.
    ``last_modified`` carries ``published`` only when it is a full ISO 8601
    datetime with a ``T`` separator — OKF §5.1 requires an explicit datetime
    for timestamp-valued keys, and the article convention records a bare
    date, which must not masquerade as one (D1).
    """
    source: dict[str, object] = {"resource": content.url}
    author = content.metadata.get("author")
    if author:
        source["author"] = author
    published = content.metadata.get("published")
    if isinstance(published, str) and "T" in published:
        source["last_modified"] = published
    return source


def build_frontmatter(content: ExtractedContent, created_at: str) -> str:
    """Build a YAML frontmatter block for *content*.

    Args:
        content: Extracted content whose metadata populates the frontmatter.
        created_at: ISO 8601 creation timestamp.

    Returns:
        String beginning and ending with ``---``, suitable for prepending to
        a Markdown document.
    """
    data: dict[str, object] = {
        "type": "reference",
        "title": content.title,
        "url": content.url,
        "source_type": content.source_type,
        "created_at": created_at,
        "tags": [],
        "read_state": "unread",
    }
    for field in ("author", "description", "published"):
        if content.metadata.get(field):
            data[field] = content.metadata[field]
    if "low_confidence" in content.metadata:
        data["low_confidence"] = content.metadata["low_confidence"]
    data["generated"] = {"by": generator_actor(), "at": created_at}
    data["sources"] = [_source_entry(content)]
    body = yaml.dump(data, allow_unicode=True, sort_keys=False)
    return f"---\n{body}---\n"


def body_sha16(markdown: str) -> str:
    """Return the D9 freshness hash of the post-frontmatter body.

    The identity is the raw UTF-8 bytes of everything after the closing
    ``---`` of the frontmatter block, exactly as stored — no normalization.
    A frontmatter-only rewrite does not move the hash; a body edit does.

    Args:
        markdown: Raw Markdown text with (or without) YAML frontmatter.

    Returns:
        The first 16 hex characters of the SHA-256 body digest. Bodyless
        frontmatter hashes the empty body deterministically.
    """
    m = FM_BLOCK.match(markdown)
    body = markdown[m.end() :] if m else markdown
    import hashlib

    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def set_summary_fields(markdown: str, summary: str, basis: str) -> str:
    """Set the bot-side ``summary`` + ``summary_basis`` frontmatter keys.

    Args:
        markdown: Raw Markdown text with YAML frontmatter.
        summary: The short bot summary (≤ 500 chars, enforced by callers).
        basis: The body hash (see :func:`body_sha16`).

    Returns:
        Modified Markdown, or the original when no frontmatter is present
        or the existing frontmatter cannot be parsed syntactically. The
        rewrite merges per S23: ``summary``/``summary_basis`` are emitted
        canonically, every other frontmatter value is carried through
        as-is (and §4 violations are normalized).
    """
    m = FM_BLOCK.match(markdown)
    if not m:
        return markdown
    try:
        new_yaml = merge_frontmatter(
            m.group(2),
            updates={"summary": summary, "summary_basis": basis},
        )
    except FrontmatterSyntaxError:
        return markdown
    return f"---\n{new_yaml}---\n{markdown[m.end() :]}"
