"""Hybrid retrieval over the vault index: exact phrase, metadata filters, BM25, term coverage, recency,
importance.

Score = coverage × (bm25_norm + title + recency + importance) + exact_phrase, where coverage is the
fraction of query terms present in the section. Coverage keeps a strong match on one incidental word
from outranking a section that actually answers the question.

Every hit carries `reasons` so `jarvis debug retrieval` can show why it ranked where it did.
Semantic (embedding) search is intentionally not here yet: add it only if measurements show
lexical + metadata retrieval misses things (see docs/architecture/memory-system.md).
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from jarvis.retrieval.index import VaultIndex

# Stored accent-free: queries are folded before the lookup.
STOPWORDS = {
    # es
    "a", "al", "algo", "algun", "alguna", "ante", "aqui", "asi", "como", "con", "cual", "cuales", "cuando",
    "cuanto", "de", "del", "desde", "donde", "dos", "el", "ella", "ellos", "en", "entre", "era", "es", "esa", "ese",
    "eso", "esta", "estan", "estas", "este", "esto", "estoy", "fue", "ha", "han", "hay", "hace", "hacer", "la",
    "las", "le", "les", "lo", "los", "mas", "me", "mi", "mis", "mucho", "muy", "nada", "ni", "no", "nos", "o",
    "otra", "otro", "para", "pero", "poco", "por", "porque", "puede", "puedes", "que", "quien", "se", "sea", "ser",
    "si", "sin", "sobre", "son", "soy", "su", "sus", "tambien", "te", "tengo", "tiene", "tienes", "ti", "todo",
    "tu", "tus", "un", "una", "unas", "uno", "unos", "va", "van", "vas", "voy", "y", "ya", "yo",
    "dime", "dame", "muestrame", "quiero", "sabes", "favor", "jarvis", "nota", "notas", "vault",
    # en
    "an", "and", "are", "can", "do", "does", "for", "from", "have", "how", "i", "in", "is", "it", "my",
    "of", "on", "or", "please", "show", "tell", "that", "the", "this", "to", "what", "when", "where", "which",
    "who", "with", "you", "your",
}
MIN_PREFIX_LEN = 4
EXCLUDED_TYPES = ("profile", "system")  # injected separately / meta notes, not search results


@dataclass
class Hit:
    path: str
    title: str
    heading: str
    snippet: str
    score: float
    reasons: dict[str, float] = field(default_factory=dict)


def fold(text: str) -> str:
    """Lowercase and strip accents, matching FTS5's `remove_diacritics`."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def query_terms(query: str) -> list[str]:
    terms = []
    for word in re.findall(r"\w+", fold(query)):
        if word in STOPWORDS or len(word) < 2 or (word.isdigit() and len(word) < 4):
            continue
        # Crude Spanish/English plural folding so "proyectos" also finds "proyecto*".
        if len(word) > 5 and word.endswith("es"):
            word = word[:-2]
        elif len(word) > 4 and word.endswith("s"):
            word = word[:-1]
        terms.append(word)
    return list(dict.fromkeys(terms))


def _fts_query(terms: list[str]) -> str:
    # Short terms match whole words only: "va" must not match "vault".
    return " OR ".join(f'"{t}"*' if len(t) >= MIN_PREFIX_LEN else f'"{t}"' for t in terms)


def _term_re(term: str) -> re.Pattern[str]:
    return re.compile(rf"\b{re.escape(term)}" + ("" if len(term) >= MIN_PREFIX_LEN else r"\b"))


def _snippet(text: str, terms: list[str], max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    folded = fold(text)
    positions = [m.start() for t in terms if (m := _term_re(t).search(folded))]
    start = max(0, min(positions) - max_chars // 4) if positions else 0
    piece = text[start : start + max_chars]
    return ("…" if start else "") + piece + ("…" if start + max_chars < len(text) else "")


def search(
    index: VaultIndex,
    query: str,
    *,
    limit: int = 5,
    tag: str | None = None,
    folder: str | None = None,
    note_type: str | None = None,
    snippet_chars: int = 600,
    per_note: int = 2,
    today: date | None = None,
) -> list[Hit]:
    terms = query_terms(query)
    if not terms:
        return []
    today = today or date.today()
    sql = (
        "SELECT s.path, s.heading, s.text, n.title, n.tags, n.importance, n.mtime, n.expires, "
        "bm25(sections_fts, 6.0, 3.0, 3.0, 1.0) AS rank "
        "FROM sections_fts JOIN sections s ON s.id = sections_fts.rowid JOIN notes n ON n.path = s.path "
        "WHERE sections_fts MATCH ?"
    )
    params: list[Any] = [_fts_query(terms)]
    if folder:
        sql += " AND s.path LIKE ?"
        params.append(folder.strip("/").replace("%", "") + "/%")
    if note_type:
        sql += " AND n.note_type = ?"
        params.append(note_type)
    else:
        sql += f" AND n.note_type NOT IN ({','.join('?' for _ in EXCLUDED_TYPES)})"
        params.extend(EXCLUDED_TYPES)
    sql += " ORDER BY rank LIMIT 60"
    rows = index.query(sql, tuple(params))
    if not rows:
        return []

    patterns = [_term_re(t) for t in terms]
    phrase = " ".join(re.findall(r"\w+", fold(query)))
    best = max(-r["rank"] for r in rows) or 1.0
    now = time.time()
    hits: list[Hit] = []
    for row in rows:
        tags = json.loads(row["tags"] or "[]")
        if tag and tag.lstrip("#").lower() not in {t.lower() for t in tags}:
            continue
        if row["expires"] and row["expires"] < today.isoformat():
            continue  # expired temporary memory
        haystack = fold(f"{row['title']} {row['heading']} {' '.join(tags)} {row['text']}")
        coverage = sum(1 for p in patterns if p.search(haystack)) / len(patterns)
        reasons = {"bm25": round(-row["rank"] / best, 3), "coverage": round(coverage, 3)}
        title = fold(row["title"])
        if any(p.search(title) for p in patterns):
            reasons["title"] = 0.25
        age_days = (now - (row["mtime"] or 0)) / 86400
        if age_days <= 7:
            reasons["recent"] = 0.15
        elif age_days <= 30:
            reasons["recent"] = 0.05
        if row["importance"]:
            reasons["importance"] = round(0.2 * float(row["importance"]), 3)
        score = coverage * sum(v for k, v in reasons.items() if k != "coverage")
        if len(phrase.split()) >= 2 and phrase in fold(row["text"]):
            reasons["exact_phrase"] = 0.5
            score += 0.5
        hits.append(Hit(
            path=row["path"], title=row["title"], heading=row["heading"],
            snippet=_snippet(row["text"], terms, snippet_chars), score=round(score, 3), reasons=reasons,
        ))

    hits.sort(key=lambda h: h.score, reverse=True)
    out: list[Hit] = []
    per_path: dict[str, int] = {}
    for hit in hits:
        if per_path.get(hit.path, 0) >= per_note:
            continue
        per_path[hit.path] = per_path.get(hit.path, 0) + 1
        out.append(hit)
        if len(out) >= limit:
            break
    return out
