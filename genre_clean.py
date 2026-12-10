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


def name_counts(rows: list[tuple]) -> list[dict]:
    """Every single genre with its track count, most used first (for the genre dropdowns)."""
    c: Counter = Counter()
    for _, _, field, _, _ in rows:
        c.update(set(split_genres(field)))
    return [{"name": n, "count": k} for n, k in sorted(c.items(), key=lambda x: (-x[1], x[0].lower()))]


def scan(rows: list[tuple], official: set[str] | None = None) -> dict:
    """Genres with counts and merge groups.

    A group = spellings of "the same" genre (Hip-Hop / Hip Hop / HipHop, Electro Pop / Electropop) or a genre whose
    capitalisation differs from the usual form (salsa -> Salsa). `best` is the proposed correct spelling (it may not
    exist in the library yet: count 0), the user decides in the UI.
    """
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
    by_key: dict[str, list[str]] = defaultdict(list)
    for g in counts:
        by_key[key(g) or "\0" + g].append(g)  # no letters at all ("?", "()"): never grouped
    official_l = {o.lower(): o for o in (official or set())}

    def best_of(variants: list[str]) -> str:
        best = max(variants, key=lambda v: (v.lower() in official_l and v == official_l[v.lower()], counts[v],
                                            v == pretty_genre(v), v[:1].isalnum()))
        if official_l.get(best.lower()) and official_l[best.lower()] != best:
            best = official_l[best.lower()]
        return best

    groups, group_of, best_for = [], {}, {}
    for k, variants in by_key.items():
        best = best_of(variants) if len(variants) > 1 else ""
        if len(variants) == 1:
            g = variants[0]
            if g != pretty_genre(g) and "." not in g and not (official and g in official):
                best = pretty_genre(g)  # only the capitalisation differs
        if not best:
            continue
        members = [{"name": v, "count": counts[v]} for v in sorted(variants, key=lambda v: -counts[v])]
        if best not in variants:
            members.append({"name": best, "count": 0, "virtual": True})
        groups.append({"key": k, "best": best, "variants": members, "total": sum(counts[v] for v in variants)})
        for v in variants:
            group_of[v], best_for[v] = k, best
    groups.sort(key=lambda x: -x["total"])
    out = []
    for g, n in counts.items():
        best = best_for.get(g, "")
        out.append({"name": g, "count": n, "samples": samples[g], "group": group_of.get(g, ""),
                    "suggest": best if best and best != g else "", "suggest_count": counts.get(best, 0) if best != g else 0,
                    "variants": [{"name": v, "count": counts[v]} for v in sorted(by_key[key(g) or "\0" + g], key=lambda v: -counts[v]) if v != g],
                    "official": (g in official) if official else None})
    out.sort(key=lambda x: (-x["count"], x["name"].lower()))
    return {"genres": out, "groups": groups, "tracks": len(rows), "untagged": untagged}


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
