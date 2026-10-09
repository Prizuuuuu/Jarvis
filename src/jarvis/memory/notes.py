"""Obsidian Markdown parsing: frontmatter, title, sections, tags, wikilinks, tasks.

Pure functions, no I/O, so the indexer and tests share exactly the same view of a note.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import yaml

HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")
TAG_RE = re.compile(r"(?<![\w/#&])#([^\W\d][\w/-]*)")
WIKILINK_RE = re.compile(r"\[\[([^\]|#^]+)")
TASK_RE = re.compile(r"^\s*[-*+]\s+\[([ xX/-])\]\s+(.*)$")
# Obsidian Tasks plugin (📅 2026-10-05) and Dataview inline fields (due:: 2026-10-05).
DUE_RE = re.compile(r"(?:📅|\bdue::?)\s*(\d{4}-\d{2}-\d{2})")
MAX_SECTION_CHARS = 1500


@dataclass(frozen=True)
class Section:
    heading: str
    level: int
    ordinal: int
    text: str


@dataclass(frozen=True)
class Task:
    text: str
    done: bool
    due: date | None
    line: int
    heading: str


@dataclass
class ParsedNote:
    path: str
    title: str
    frontmatter: dict[str, Any]
    tags: list[str]
    links: list[str]
    sections: list[Section] = field(default_factory=list)
    tasks: list[Task] = field(default_factory=list)


def split_frontmatter(text: str) -> tuple[dict[str, Any], str, int]:
    """Return (frontmatter, body, number of lines consumed). Invalid YAML is treated as no frontmatter."""
    if not text.startswith("---"):
        return {}, text, 0
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text, 0
    for i in range(1, len(lines)):
        if lines[i].strip() in ("---", "..."):
            try:
                data = yaml.safe_load("\n".join(lines[1:i])) or {}
            except yaml.YAMLError:
                return {}, text, 0
            if not isinstance(data, dict):
                return {}, text, 0
            return data, "\n".join(lines[i + 1 :]), i + 1
    return {}, text, 0


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [v.strip().lstrip("#") for v in re.split(r"[,\s]+", value) if v.strip()]
    if isinstance(value, list):
        return [str(v).strip().lstrip("#") for v in value if str(v).strip()]
    return [str(value)]


def _parse_due(text: str) -> date | None:
    match = DUE_RE.search(text)
    if not match:
        return None
    try:
        return date.fromisoformat(match.group(1))
    except ValueError:
        return None


def _chunk(text: str, limit: int = MAX_SECTION_CHARS) -> list[str]:
    """Split long sections on paragraph boundaries so retrieval returns focused excerpts."""
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    current = ""
    for para in re.split(r"\n\s*\n", text):
        if current and len(current) + len(para) + 2 > limit:
            chunks.append(current)
            current = ""
        while len(para) > limit:
            chunks.append(para[:limit])
            para = para[limit:]
        current = f"{current}\n\n{para}" if current else para
    if current:
        chunks.append(current)
    return chunks


def parse_note(path: str, text: str) -> ParsedNote:
    frontmatter, body, offset = split_frontmatter(text.replace("\r\n", "\n"))
    stem = path.rsplit("/", 1)[-1].removesuffix(".md")

    tags = set(_as_list(frontmatter.get("tags")) + _as_list(frontmatter.get("tag")))
    links: list[str] = []
    tasks: list[Task] = []
    raw_sections: list[tuple[str, int, list[str]]] = [("", 0, [])]
    first_h1: str | None = None
    in_fence = False

    for idx, line in enumerate(body.split("\n")):
        if FENCE_RE.match(line):
            in_fence = not in_fence
            raw_sections[-1][2].append(line)
            continue
        if not in_fence:
            heading = HEADING_RE.match(line)
            if heading:
                level, title = len(heading.group(1)), heading.group(2).strip()
                if level == 1 and first_h1 is None:
                    first_h1 = title
                raw_sections.append((title, level, []))
                continue
            tags.update(TAG_RE.findall(line))
            links.extend(link.strip() for link in WIKILINK_RE.findall(line))
            task = TASK_RE.match(line)
            if task:
                tasks.append(Task(
                    text=task.group(2).strip(),
                    done=task.group(1) in "xX-",
                    due=_parse_due(task.group(2)),
                    line=idx + offset + 1,
                    heading=raw_sections[-1][0],
                ))
        raw_sections[-1][2].append(line)

    title = str(frontmatter.get("title") or first_h1 or stem)
    sections: list[Section] = []
    for section_title, level, lines in raw_sections:
        content = "\n".join(lines).strip()
        if not content:
            continue  # a bare heading is not retrievable content (it would waste a result slot)
        for part in _chunk(content):
            sections.append(Section(heading=section_title or title, level=level, ordinal=len(sections), text=part))
    if not sections:
        # Title-only notes must still be findable.
        sections.append(Section(heading=title, level=0, ordinal=0, text=title))
    return ParsedNote(
        path=path, title=title, frontmatter=frontmatter,
        tags=sorted(tags), links=sorted(set(links)), sections=sections, tasks=tasks,
    )
