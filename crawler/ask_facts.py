"""Small, verifiable answers for explicit credits and shared performances."""
import re

from . import guardrails
from .show_roles import seasons

CREDITS = {"COMPOSED": "sáng tác", "PRODUCED": "sản xuất", "PERFORMED": "trình bày",
           "FEATURED_ON": "góp giọng", "TRACK_OF": "thuộc album", "RELEASED_BY": "phát hành"}
ARTIST_ROLES = {"PERFORMED", "COMPOSED", "PRODUCED", "FEATURED_ON"}


def words(text):
    return " ".join(re.findall(r"\w+", guardrails.folded(text or "")))


def contains(text, name):
    return bool(name and f" {words(name)} " in f" {words(text)} ")


def show_title(ev):
    """Require the actual show/year in the source. Never infer a season from upload date."""
    fields = (ev.get("quote"), ev.get("title"))
    for season in seasons().values():
        title = f"{season['show_name']} {season['year']}"
        if any(contains(text, title) for text in fields):
            return title
    return ""


def bindings(question, seeds):
    value = words(question)
    for seed in seeds:
        if seed["type"] not in {"Person", "Group"}:
            continue
        aliases = {words(n) for n in [seed["name"], *seed.get("names", [])] if n}
        for alias in sorted(aliases, key=len, reverse=True):
            match = re.search(rf"\b{re.escape(alias)} (?:da |tung )?(sang tac|san xuat|trinh bay|the hien|song ca|hat)\b", value)
            if match:
                yield seed["id"], {"sang tac": "COMPOSED", "san xuat": "PRODUCED"}.get(match[1], "PERFORMED")
                break


def covers(item, seeds, analysis, question):
    """Roles must meet on a single work, with the right named people in the right roles."""
    edges = item["edges"]
    works = {n["id"] for n in item["nodes"] if n["type"] == "Song"}
    if len(works) != 1:
        return False
    work = next(iter(works))
    pairs = {(e["source"], e["relation"]) for e in edges if e["target"] == work}
    roles = {role for _, role in pairs} | {e["relation"] for e in edges if e["source"] == work}
    if not set(analysis["required_roles"]) <= roles:
        return False
    ids = {v for e in edges if work in (e["source"], e["target"]) for v in (e["source"], e["target"])}
    if not all(n["id"] in ids for n in seeds) or not set(bindings(question, seeds)) <= pairs:
        return False
    if analysis.get("vocal") and len({a for a, r in pairs if r in {"PERFORMED", "FEATURED_ON"}}) < 2:
        return False
    return True


def shared_performance(subjects, items, context, mentions, need_show):
    """Two performance edges for the same song. Require one common recording for a show."""
    ids = {s["id"] for s in subjects}
    by_id = {c["source_id"]: c for c in context}
    for item in items:
        pair = item["edges"][:2]
        if {e["source"] for e in pair} != ids or len({e["target"] for e in pair}) != 1:
            continue
        if not all(e["relation"] in {"PERFORMED", "FEATURED_ON"} for e in pair):
            continue
        song = next((n["name"] for n in item["nodes"] if n["id"] == pair[0]["target"] and n["type"] == "Song"), None)
        if not song:
            continue
        for ev in pair[0]["evidence"]:
            first = by_id.get(ev.get("evidence_id"))
            show = show_title(ev)
            if not first or not first["url"] or (need_show and not show):
                continue
            if not contains(first["text"], song) or not all(mentions(first["text"], a) for a in subjects):
                continue
            for other in pair[1]["evidence"]:
                second = by_id.get(other.get("evidence_id"))
                if second and first["url"] == second["url"] and first["text"] == second["text"]:
                    where = f" trong chương trình {show}" if need_show else ""
                    return f'{subjects[0]["name"]} và {subjects[1]["name"]} cùng trình bày “{song}”{where}.', [first, second], "ok"
    return None


def show_answer(subjects, context, mentions):
    if len(subjects) != 2:
        return None
    ids = {s["id"] for s in subjects}
    for c in context:
        edge = c["graph_path"][0]
        if edge["relation"] != "COLLABORATED_WITH" or {edge["source"], edge["target"]} != ids:
            continue
        show = show_title({"quote": c["text"], "title": c["title"]})
        if show and c.get("url") and all(mentions(c["text"], artist) for artist in subjects):
            return f'{subjects[0]["name"]} và {subjects[1]["name"]} cùng được ghi tên trong phần trình diễn của chương trình {show}.', [c], "ok"
    return None


def credit_answer(question, bundle, context, mentions):
    analysis, seeds = bundle["analysis"], bundle["seeds"]
    value = words(question)
    roles = set(analysis.get("required_roles", []))
    listing = analysis["intents"] == ["DISCOGRAPHY"] and len(seeds) == 1
    if listing:
        roles = {"PERFORMED"}
    if set(analysis["intents"]) - {"SONG_CREDITS", "DISCOGRAPHY", "AFFILIATION", "RELEASE", "COLLABORATION"}:
        return None
    if not roles or analysis.get("temporal", {}).get("mode") not in ("history", None):
        return None
    if re.search(r"\b(?:bao nhieu|tai sao|vi sao|khi nao|nam nao|o dau|dau tien|nhieu nhat|khong|chuong trinh|show)\b", value):
        return None
    if not re.search(r"\b(?:bai|ca khuc|album|ai|mv)\b", value):
        return None
    by_id = {c["source_id"]: c for c in context}
    named_song = len(seeds) == 1 and seeds[0]["type"] == "Song"
    limit = 20 if named_song else 3 if len(seeds) == 1 else 1
    lines, cited = [], []
    partial = None
    criteria = {**analysis, "required_roles": roles}
    for item in bundle["items"]:
        nodes = {n["id"]: n for n in item["nodes"]}
        if not covers(item, seeds, criteria, question):
            continue
        song = next(n for n in item["nodes"] if n["type"] == "Song")
        selected = []
        for edge in item["edges"]:
            role = edge["relation"]
            if role not in roles and not (role == "FEATURED_ON" and analysis.get("vocal")):
                continue
            person = role in ARTIST_ROLES
            other = nodes[edge["source" if person else "target"]]
            if edge["target" if person else "source"] != song["id"]:
                continue
            artist = next((n for n in seeds if n["id"] == other["id"]), None)
            for ev in edge["evidence"]:
                c = by_id.get(ev.get("evidence_id"))
                if not c or not c.get("url"):
                    continue
                text = re.sub(r"https?://\S+", "", c["text"])
                if role == "COMPOSED" and not re.search(r"\b(?:sang tac|nhac|loi|songwriters?|composer|tac gia|written by|music by)\b", words(text)):
                    continue
                if role == "PRODUCED" and not re.search(r"\b(?:san xuat|producer|produced|prod|hoa am)\b", words(text)):
                    continue
                if role == "RELEASED_BY":
                    if not contains(text, other["name"]) or not re.search(r"©|℗|\(c\)|copyright|licensed|phat hanh|label", guardrails.folded(text)):
                        continue
                elif artist and person:
                    if not mentions(text, artist):
                        continue
                elif not contains(text, other["name"]):
                    continue
                selected.append((edge, c, other["name"]))
                break

        def complete(proof, requirements):
            return covers({**item, "edges": [e for e, _, _ in proof]}, seeds, requirements, question)

        needed = criteria
        missing_label = not complete(selected, needed)
        if missing_label:
            if "RELEASED_BY" not in roles or not roles & ARTIST_ROLES:
                continue
            needed = {**criteria, "required_roles": roles - {"RELEASED_BY"}}
            if not complete(selected, needed):
                continue
        # Prune unrelated expansions, keeping only a minimal connected proof.
        for i in reversed(range(len(selected))):
            smaller = selected[:i] + selected[i+1:]
            if complete(smaller, needed):
                selected = smaller
        if not any(contains(c["text"], song["name"]) or contains(c["title"], song["name"]) for _, c, _ in selected):
            continue
        facts, album = [], ""
        for edge, _, name in selected:
            role = edge["relation"]
            if role == "TRACK_OF":
                album = f' thuộc album “{name}”'
            else:
                facts.append(f'{name} {CREDITS[role]}')
        line = f'“{song["name"]}”' + (" do " + ", ".join(facts) if facts else "") + album + "."
        if missing_label:
            partial = (line + " Nguồn hiện có chưa xác nhận rõ tên đơn vị phát hành.", [c for _, c, _ in selected])
            continue
        if line not in lines:
            lines.append(line)
            cited.extend(c for _, c, _ in selected)
        if len(lines) >= limit:
            break
    if lines:
        if named_song and len(roles) == 1 and roles <= ARTIST_ROLES:
            verb = CREDITS[next(iter(roles))]
            names = list(dict.fromkeys(c["graph_path"][0]["source_name"] for c in cited))
            return f'Các nguồn ghi nhận {", ".join(names)} {verb} “{seeds[0]["name"]}”.', cited, "ok"
        return "\n".join(lines), cited, "ok"
    return (*partial, "partial") if partial else None
