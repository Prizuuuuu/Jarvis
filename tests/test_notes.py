from datetime import date

from jarvis.memory.notes import parse_note, split_frontmatter

NOTE = """---
title: Proyecto Atlas
tags: [trabajo, cliente]
importance: 0.9
---
# Ignored H1 because frontmatter has a title

Intro con #idea y enlace a [[Ana López|Ana]].

## Tareas
- [ ] Enviar propuesta 📅 2026-10-05
- [x] Reunión de arranque
- [ ] Revisar contrato due:: 2026-10-01
- [ ] Sin fecha

## Código
```python
# not a heading
x = "#notatag"
```
"""


def test_frontmatter_title_tags_links() -> None:
    note = parse_note("Proyectos/Atlas.md", NOTE)
    assert note.title == "Proyecto Atlas"
    assert note.frontmatter["importance"] == 0.9
    assert note.tags == ["cliente", "idea", "trabajo"]
    assert note.links == ["Ana López"]


def test_sections_and_code_fences() -> None:
    note = parse_note("Proyectos/Atlas.md", NOTE)
    headings = [s.heading for s in note.sections]
    assert "Tareas" in headings and "Código" in headings
    assert "not a heading" not in headings
    assert "notatag" not in note.tags


def test_tasks_with_due_dates() -> None:
    tasks = parse_note("a.md", NOTE).tasks
    assert [(t.text.split(" ")[0], t.done, t.due) for t in tasks] == [
        ("Enviar", False, date(2026, 10, 5)),
        ("Reunión", True, None),
        ("Revisar", False, date(2026, 10, 1)),
        ("Sin", False, None),
    ]
    assert tasks[0].heading == "Tareas"
    assert tasks[0].line == 11  # 1-based line in the file, frontmatter included


def test_title_fallbacks() -> None:
    assert parse_note("x/Mi nota.md", "texto").title == "Mi nota"
    assert parse_note("x/a.md", "# Título real\ntexto").title == "Título real"


def test_invalid_frontmatter_is_ignored() -> None:
    fm, _body, n = split_frontmatter("---\n: : bad yaml [\n---\nbody")
    assert fm == {} and n == 0


def test_long_sections_are_chunked() -> None:
    para = ("palabra " * 100).strip()
    text = "# T\n" + "\n\n".join([para] * 6)
    note = parse_note("a.md", text)
    assert len(note.sections) > 1
    assert all(len(s.text) <= 1500 for s in note.sections)
