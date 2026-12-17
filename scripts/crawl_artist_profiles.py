"""Collect public biography claims from season tables and linked biographies."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import urljoin, urlsplit

from lxml import html
import requests

from crawler.config import ROOT

WIKI = "https://vi.wikipedia.org/wiki/"
SEASONS = {
    "SHOW_001": 'Anh trai "say hi" (mùa 1)',
    "SHOW_002": 'Anh trai "say hi" (mùa 2)',
    "SHOW_003": 'Tinh hà "say hi" (mùa 1)',
    "SHOW_004": "Anh trai vượt ngàn chông gai (mùa 1)",
    "SHOW_005": "Anh trai vượt ngàn chông gai (mùa 2)",
    "SHOW_006": "Tân binh toàn năng (mùa 1)",
    "SHOW_015": "Chị đẹp đạp gió rẽ sóng (mùa 1)",
    "SHOW_016": "Chị đẹp đạp gió rẽ sóng (mùa 2)",
    "SHOW_029": 'Em xinh "say hi" (mùa 1)',
}
COLUMNS = ("artist_id", "field", "value", "source_url", "status", "verified_at",
           "valid_from", "valid_to", "evidence")
NAME = r"[A-ZÀ-ỸĐ][^\W\d_]+(?:\s+[A-ZÀ-ỸĐ][^\W\d_]+){1,6}"
YEAR = re.compile(r"(?:19|20)\d{2}")


def identity(value):
    return "".join(ch.casefold() for ch in unicodedata.normalize("NFC", value) if ch.isalnum())


def text(node):
    pieces = node.xpath(".//text()[not(ancestor::sup or ancestor::style or ancestor::script)]")
    return re.sub(r"\s+([,.):;])", r"\1", " ".join(" ".join(pieces).split()))


def public_page(url):
    response = requests.get(url, headers={"User-Agent": "VN Music Radar/1.0 (public artist data sourcing)"},
                            timeout=15)
    response.raise_for_status()
    parsed = html.fromstring(response.content)
    if urlsplit(response.url).hostname != "vi.wikipedia.org":
        raise ValueError(f"Unexpected source URL: {response.url}")
    revision_url = parsed.xpath('/html/head/link[@rel="dc:isVersionOf"]/@href')
    source = response.url
    about = parsed.get("about") or ""
    revision = re.search(r"/revision/(\d+)", about)
    if revision and revision_url:
        source = f"https://vi.wikipedia.org/w/index.php?oldid={revision[1]}"
    return parsed, source


def date_value(raw):
    if YEAR.fullmatch(raw):
        return raw
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        try:
            return date.fromisoformat(raw).isoformat()
        except ValueError:
            return None
    match = re.search(r"(\d{1,2})\s+tháng\s+(\d{1,2})\s*[,năm ]+\s*((?:19|20)\d{2})", raw)
    if not match:
        match = re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})[/.-]((?:19|20)\d{2})", raw)
    if match:
        try:
            day, month, year = map(int, match.groups())
            return date(year, month, day).isoformat()
        except ValueError:
            return None
    return None


def grid_rows(rows):
    active = {}
    for row in rows:
        columns = {key: entry[0] for key, entry in active.items()}
        active = {key: (cell, span - 1) for key, (cell, span) in active.items() if span > 1}
        column = 0
        for cell in row.xpath("./th|./td"):
            while column in columns:
                column += 1
            for _ in range(int(cell.get("colspan") or 1)):
                columns[column] = cell
                span = int(cell.get("rowspan") or 1)
                if span > 1:
                    active[column] = (cell, span - 1)
                column += 1
        yield columns


def table_claims(show, names, roster):
    document, source = public_page(WIKI + SEASONS[show].replace(" ", "_"))
    claims = []
    biographies = defaultdict(set)
    for table in document.xpath('//table[contains(concat(" ",normalize-space(@class)," ")," wikitable ")]'):
        rows = table.xpath(".//tr")
        if not rows:
            continue
        headers = [text(cell).casefold() for cell in rows[0].xpath("./th|./td")]
        if not headers or headers[0] not in {"anh trai", "anh tài", "em xinh", "chị đẹp", "tên khai sinh"}:
            continue
        if not set(headers) & {"năm sinh", "ngày sinh"} or "kết quả" not in " ".join(headers):
            continue
        for columns in grid_rows(rows[1:]):
            if len(columns) < 3:
                continue
            by_header = {header: columns[i] for i, header in enumerate(headers) if i in columns}
            name_cell = by_header.get("nghệ danh", columns[0])
            display_name = text(name_cell)
            names_to_match = [display_name]
            if "tên khai sinh" in by_header:
                names_to_match.append(text(by_header["tên khai sinh"]))
            owner = set().union(*(names[show].get(identity(name), set()) for name in names_to_match))
            if len(owner) != 1:
                continue
            artist = next(iter(owner))
            if show not in roster[artist]["shows"]:
                continue
            def add(field, value):
                if value:
                    claims.append((artist, field, value, source, display_name, 1))
            if "tên khai sinh" in by_header and re.fullmatch(NAME, text(by_header["tên khai sinh"])):
                add("legal_name", text(by_header["tên khai sinh"]))
            for label in ("năm sinh", "ngày sinh"):
                if label in by_header:
                    add("birth_date", date_value(text(by_header[label])))
            if "nghề nghiệp" in by_header:
                role = text(by_header["nghề nghiệp"])
                if 2 <= len(role) < 140 and not re.search(r"\d", role):
                    add("role", re.sub(r"\s*/\s*", ", ", role))
            if "quê quán" in by_header and len(text(by_header["quê quán"])) < 100:
                add("hometown", text(by_header["quê quán"]))
            for href in name_cell.xpath(".//a/@href"):
                target = urljoin(source, href)
                if target.startswith(WIKI) and ":" not in target.removeprefix(WIKI):
                    biographies[artist].add(target)
    return claims, biographies


def person_claims(artist, url, known_names):
    doc, source = public_page(url)
    infoboxes = doc.xpath('//table[contains(concat(" ",normalize-space(@class)," ")," infobox ")]')
    if not infoboxes:
        return []
    box = infoboxes[0]
    cells = {text(th).casefold(): td
              for row in box.xpath(".//tr")
              for th in row.xpath("./th[1]") for td in row.xpath("./td[1]")}
    labels = {label: text(cell) for label, cell in cells.items()}
    paragraphs = doc.xpath('//div[contains(concat(" ",normalize-space(@class)," ")," mw-parser-output ")]/p[not(@class)]')
    lead = " ".join(text(p) for p in paragraphs[:2])[:1200]
    if not lead:
        lead = " ".join(text(p) for p in doc.xpath("//section[@data-mw-section-id='0']/p")[:2])[:1200]
    check = identity(lead[:420])
    if not any(len(name) >= 3 and name in check for name in known_names):
        return []
    if not set(labels) & {"sinh", "ngày sinh", "tên khai sinh", "nghề nghiệp"}:
        return []
    claims = []
    def add(field, value, evidence):
        if value:
            claims.append((artist, field, value, source, evidence, 2))
    birth_cell = cells.get("sinh")
    if birth_cell is None:
        birth_cell = cells.get("ngày sinh")
    birth = [] if birth_cell is None else birth_cell.xpath(
        './/*[contains(concat(" ",normalize-space(@class)," ")," bday ")]'
    )
    raw_birth = text(birth[0]) if birth else labels.get("sinh", labels.get("ngày sinh", ""))
    add("birth_date", date_value(raw_birth), raw_birth[:160])
    legal = labels.get("tên khai sinh") or labels.get("tên thật")
    if not legal:
        match = re.search(rf"(?:tên thật|tên khai sinh)\s*(?:là\s+|:\s*)?({NAME})(?=[,);.]|\s+sinh)", lead)
        if not match:
            match = re.match(rf"({NAME})\s*\(\s*(?:sinh|ngày)\b", lead)
        if match:
            legal = match[1]
    if legal and re.fullmatch(NAME, legal):
        add("legal_name", legal, legal)
    for label in ("quê quán", "nguyên quán", "nơi sinh"):
        place = labels.get(label, "")
        if 2 <= len(place) < 100 and not re.search(r"\d", place) and place.count("Việt Nam") <= 1:
            add("hometown", place if label != "nơi sinh" else place + " (nơi sinh)", label + " " + place)
            break
    def list_value(label):
        if label not in cells:
            return ""
        parts = cells[label].xpath(".//li")
        return ", ".join(text(node) for node in parts if text(node)) if parts else labels[label]
    role = list_value("nghề nghiệp")
    if 2 <= len(role) < 140 and not re.search(r"[{}]|mw-parser", role):
        add("role", re.sub(r"\s*/\s*", ", ", role), role)
    alias = list_value("tên khác") or list_value("biệt danh")
    if alias and len(alias) < 95 and identity(alias) not in known_names:
        add("aliases", alias, alias)
    return claims


def select_claims(candidates, artist_ids, checked):
    by_field = defaultdict(list)
    for row in candidates:
        if row[0] in artist_ids:
            by_field[row[:2]].append(row)
    output = []
    for (artist, field), items in sorted(by_field.items()):
        comparable = [identity(row[2]) for row in items]
        if field == "birth_date":
            comparable = [row[2][:4] for row in items]
        conflict = field in {"birth_date", "legal_name", "hometown"} and len(set(comparable)) > 1
        if field == "birth_date" and len({r[2] for r in items if len(r[2]) == 10}) > 1:
            conflict = True
        if conflict and any(row[5] == 3 for row in items):
            # The reviewed press row takes precedence over a secondary compilation.
            items = [row for row in items if row[5] == 3]
            conflict = len({row[2] for row in items}) > 1
        ranked = sorted(items, key=lambda row: (row[5], len(row[2]) if field == "birth_date" else 0,
                                                 row[2], row[3]), reverse=True)
        selected = ranked if conflict else ranked[:1]
        for _, _, value, source, evidence, _ in dict.fromkeys(selected):
            output.append(dict(zip(COLUMNS, (artist, field, value, source,
                                             "pending" if conflict else "verified", checked, "", "", evidence))))
    return output


def crawl(roster, reviewed, checked):
    names = defaultdict(lambda: defaultdict(set))
    for artist, row in roster.items():
        for show in row["shows"]:
            names[show][identity(row["name"])].add(artist)
    with (ROOT / "seeds/magazine_contestants.csv").open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            artist, show = row["artist_id"], row["show_id"]
            if artist not in roster or show not in roster[artist]["shows"] or row["role"] != "CONTESTANT_ON":
                continue
            for name in (row["published_name"], *row["aliases"].split("|")):
                if key := identity(name):
                    names[show][key].add(artist)
    candidates, errors = [], []
    biography = defaultdict(set)
    for show in SEASONS:
        try:
            rows, links = table_claims(show, names, roster)
            candidates.extend(rows)
            for artist, urls in links.items():
                biography[artist].update(urls)
        except (requests.RequestException, ValueError) as error:
            errors.append([show, str(error)])
    tasks = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        for key, urls in biography.items():
            known = {name for show in roster[key]["shows"] for name, owners in names[show].items() if owners == {key}}
            # Conflicting biographies within one season are left for review.
            if len(urls) == 1:
                url = next(iter(urls))
                tasks[pool.submit(person_claims, key, url, known)] = (key, url)
        for task, (key, url) in tasks.items():
            try:
                candidates.extend(task.result())
            except (requests.RequestException, ValueError) as error:
                errors.append([key, url, str(error)])
    candidates.extend(reviewed)
    output = select_claims(candidates, roster, checked)
    present = defaultdict(set)
    for row in output:
        if row["status"] == "verified":
            present[row["artist_id"]].add(row["field"])
    return output, {
        "roster": len(roster), "checked_at": checked,
        "artists_with_new_verified_fields": len(present),
        "verified_by_field": dict(Counter(field for fields in present.values() for field in fields)),
        "missing": {key: {"name": row["name"], "fields": sorted(
            {"legal_name", "birth_date", "hometown", "role", "aliases"} - present[key])}
                    for key, row in roster.items()},
        "review": [row for row in output if row["status"] == "pending"],
        "fetch_errors": errors,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--roster", type=Path, required=True, help="JSON from /api/magazine/artists")
    parser.add_argument("--checked", type=date.fromisoformat, required=True)
    parser.add_argument("--claims", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--reviewed", type=Path)
    args = parser.parse_args()
    roster = {row["id"]: row for row in json.loads(args.roster.read_text())}
    reviewed = []
    if args.reviewed:
        with args.reviewed.open(encoding="utf-8-sig", newline="") as stream:
            reviewed = [(r["artist_id"], r["field"], r["value"], r["source_url"], r["evidence"], 3)
                        for r in csv.DictReader(stream)]
    claims, report = crawl(roster, reviewed, args.checked.isoformat())
    with args.claims.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(claims)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print({key: report[key] for key in ("roster", "artists_with_new_verified_fields", "verified_by_field")})


if __name__ == "__main__":
    main()
