"""Genre cleanup for comma-separated genre fields ("Trap, Bass, Future Bass").

Pure logic, no Music app and no network here:
  scan(rows)            -> every individual genre with its track count, sample tracks and a merge suggestion
  plan(rows, mapping)   -> the tracks whose genre field would change (and the new text)

`rows` are (index, persistentID, genre_field, name, artist) as read by music_app.read_genres().
`mapping` is {old_genre: new_text}; new_text "" / None removes the genre, "A, B" splits it into two.
Genres missing from the mapping stay as they are.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict

from genre_suggest import pretty_genre

SEP = ", "


def split_genres(field: str) -> list[str]:
    return [g.strip() for g in (field or "").split(",") if g.strip()]


def join_genres(genres: list[str]) -> str:
    seen, out = set(), []
    for g in genres:
        if g.lower() not in seen:  # a genre twice in one field (also differing only in case) is kept once
            seen.add(g.lower()); out.append(g)
    return SEP.join(out)


def key(genre: str) -> str:
    """'Hip-Hop', 'Hip Hop', 'hip hop' and 'HipHop' share one key; '&' counts as 'and'."""
    return re.sub(r"[\W_]", "", genre.lower().replace("&", "and"))  # unicode-aware: Cyrillic etc. keep their letters


def scan(rows: list[tuple], official: set[str] | None = None) -> dict:
    counts: Counter = Counter()
    samples: dict[str, list[str]] = defaultdict(list)
    untagged = 0
    for _, _, field, name, artist in rows:
        gs = split_genres(field)
        untagged += not gs
        for g in set(gs):
            counts[g] += 1
            if len(samples[g]) < 4:
                samples[g].append(f"{artist} - {name}")
    groups: dict[str, list[str]] = defaultdict(list)
    for g in counts:
        groups[key(g)].append(g)
    official_l = {o.lower(): o for o in (official or set())}
    out = []
    for g, n in counts.items():
        variants = groups[key(g)] if key(g) else [g]  # no letters at all ("?", "()"): never grouped
        suggest = ""
        if len(variants) > 1:  # spelling variants: merge into the most-used one (an official spelling wins)
            best = max(variants, key=lambda v: (v.lower() in official_l and v == official_l[v.lower()], counts[v], v == pretty_genre(v), v[:1].isalnum()))
            if official_l.get(best.lower()) and official_l[best.lower()] != best:
                best = official_l[best.lower()]
            suggest = best if best != g else ""
        elif g != pretty_genre(g) and "." not in g and not (official and g in official):
            suggest = pretty_genre(g)  # only the capitalisation differs
        out.append({"name": g, "count": n, "samples": samples[g], "suggest": suggest,
                    "variants": sorted(v for v in variants if v != g),
                    "official": (g in official) if official else None})
    out.sort(key=lambda x: (-x["count"], x["name"].lower()))
    return {"genres": out, "tracks": len(rows), "untagged": untagged}


def apply_mapping(field: str, mapping: dict) -> str:
    out: list[str] = []
    for g in split_genres(field):
        if g in mapping:
            out += split_genres(mapping[g] or "")
        else:
            out.append(g)
    return join_genres(out)


def plan(rows: list[tuple], mapping: dict) -> list[tuple]:
    """[(index, persistentID, old field, new field, name, artist)] for tracks that change."""
    mapping = {k: v for k, v in mapping.items() if v is None or v.strip() != k}
    changes = []
    for i, pid, field, name, artist in rows:
        if not field:
            continue
        new = apply_mapping(field, mapping)
        if new != field:
            changes.append((i, pid, field, new, name, artist))
    return changes
