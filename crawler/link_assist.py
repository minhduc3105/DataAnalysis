from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from . import stage2
from .common import normalize_name
from .config import ROOT
from .edge_rules import NON_MUSIC_PREFIX, cue_check, has_proper_name, is_role_noun, show_out_of_scope, strip_name_note, strong_dispute
from .graph import COMPETITION
from .model_contract import fits_signature
from .preprocess import split_sentences

ALIASES = ROOT / "seeds" / "link_aliases.csv"
REVIEWER = "auto-link-v2"
AUTO_PREFIX = "auto-link"
SWAP = {"Person": "Group", "Group": "Person", "Show": "Event", "Event": "Show"}
# Không bỏ "DJ": DJ Thanh Thảo khác ca sĩ Thanh Thảo.
TITLE = re.compile(r"^(?:(?:nam |nu )?ca si|nhac si|rapper|producer|mc)\s+")
# SLM tạo Company/Event/Brand mới phần lớn là địa danh, đội bóng, cơ quan; Show mới phần lớn là phim, thi hoa hậu, biến thể tên show seeds.
NEW_TYPES = {"Person", "Group", "Song", "Album"}
NOT_GROUP = re.compile(r"^(?:u\d{2}|clb|doi tuyen|doi|team|nha)\b")
# Event mới chỉ tự tạo khi tên có dấu hiệu sự kiện âm nhạc; còn lại thường là địa danh, nhà hát, sân vận động.
MUSIC_EVENT = re.compile(r"\b(?:concert|awards?|tour|unitour|gala|mama|liveshow|showcase|countdown|fan ?meeting|dem nhac)\b|fest(?:ival)?\b")
# NSND Anh Tú, NSND Hoàng Dũng là diễn viên lão thành, trùng tên ca sĩ trẻ trong đồ thị: không tự bỏ danh hiệu.
HONOR = re.compile(r"^(?:nsnd|nsut|nghe si nhan dan|nghe si uu tu)\s")
# Bỏ cả chữ "năm" đứng trước: "Rap Việt mùa 3 năm 2023" còn sót "nam" sẽ bị đọc thành "Việt Nam".
YEAR = re.compile(r"\b(?:nam )?((?:19|20)\d{2})\b")
SEASON = re.compile(r"\bmua (\d+)\b")
GENERIC = {normalize_name(w) for w in (
    "chương trình", "show", "concert", "live concert", "private show", "liveshow", "live show", "sự kiện", "đêm nhạc", "gameshow", "game show",
    "album", "mv", "ca khúc", "bài hát", "nhóm nhạc", "ban nhạc", "công ty", "sân khấu", "lễ trao giải",
    "giải thưởng", "tập", "mùa", "chung kết", "bán kết", "vòng", "đội", "team", "nghệ sĩ", "ca sĩ", "nhạc sĩ",
    "đạo diễn", "diễn viên", "MV mới", "bài hát mới", "ca khúc mới", "teaser", "trailer", "single", "EP",
)}


def _base(name: str) -> str:
    name = f" {SEASON.sub(' ', YEAR.sub(' ', name))} ".replace(" viet nam ", " ").replace(" vietnam ", " ")
    return " ".join(name.split())


def _show_index(by_id: dict[str, dict]) -> dict[str, list[tuple[dict, str, str]]]:
    series = defaultdict(list)
    for e in by_id.values():
        if e.get("entity_type") != "Show":
            continue
        norm = normalize_name(e["canonical_name"])
        year = re.search(r"năm (\d{4})", e.get("notes", ""))
        year = year.group(1) if year else (YEAR.search(norm).group(1) if YEAR.search(norm) else "")
        season = SEASON.search(norm)
        season = season.group(1) if season else ""
        for part in {e["canonical_name"], *e["canonical_name"].split(" - ")}:
            key = _base(normalize_name(part))
            if key and all(x[0]["entity_id"] != e["entity_id"] for x in series[key]):
                series[key].append((e, year, season))
    return series


def _pick_season(key: str, doc_year: str, series: dict) -> tuple[str, str]:
    seasons = series.get(_base(key), [])
    if not seasons:
        return "", ""
    season = SEASON.search(key)
    year = YEAR.search(key)
    if season:
        hit, how = [s for s in seasons if s[2] == season.group(1)], "mùa ghi trong tên"
    elif year:
        hit, how = [s for s in seasons if s[1] == year.group(1)], "năm ghi trong tên"
    else:
        hit, how = [s for s in seasons if s[1] == doc_year], "năm đăng bài"
    return (hit[0][0]["entity_id"], f"show theo {how}") if len(hit) == 1 else ("", "")


class Resolver:
    def __init__(self, link_rows: list[dict], doc_years: dict[str, str]):
        # Chỉ tra nút GĐ1: nút stage2 cũ có cả show rác lẫn danh xưng; nút còn qua luật sẽ được tạo lại cùng ID.
        self.by_id, self.names = stage2._type_inventory(include_approved=False)
        self.types_of = defaultdict(set)
        for etype, key in self.names:
            self.types_of[key].add(etype)
        self.series = _show_index(self.by_id)
        self.alias = {(r["entity_type"], normalize_name(r["mention"])): r["entity_id"] for r in stage2._read_csv(ALIASES) if r.get("entity_id") in self.by_id}
        docs = defaultdict(set)
        for r in link_rows:
            docs[(r["entity_type"], normalize_name(r["mention"]))].add(r["document_id"])
        self.doc_freq = {k: len(v) for k, v in docs.items()}
        self.doc_years = doc_years

    def _lookup(self, etype: str, key: str) -> tuple[str, str]:
        hit = self.names.get((etype, key), [])
        if len(hit) == 1:
            return hit[0]["entity_id"], ""
        if hit:
            return "", "nhiều ứng viên cùng tên"
        other = self.names.get((SWAP.get(etype, ""), key), [])
        if len(other) == 1:
            return other[0]["entity_id"], f"đổi loại {etype}→{SWAP[etype]}"
        return "", ""

    def resolve(self, text: str, etype: str, document_id: str) -> tuple[str, str, str]:
        """Return (linked_entity_id, decision, rule); decision '' means still pending."""
        key = normalize_name(text)
        if (etype, key) in self.alias:
            return self.alias[(etype, key)], "accepted", "alias thủ công"
        if not key or key in GENERIC or key.isdigit() or is_role_noun(key):
            return "", "rejected", "tên chung, không phải thực thể"
        if etype in {"Show", "Event"} and show_out_of_scope(key):
            return "", "rejected", "show/sự kiện ngoài phạm vi âm nhạc"
        if etype in {"Show", "Event"} and not has_proper_name(key):
            return "", "rejected", "tên show/sự kiện chung chung"
        if etype in {"Person", "Group"} and NON_MUSIC_PREFIX.match(key):
            return "", "rejected", "danh xưng nghề ngoài âm nhạc"
        if HONOR.match(key):
            return "", "", "có danh hiệu NSND/NSƯT, cần người duyệt"
        stripped = TITLE.sub("", key)
        if is_role_noun(stripped):
            return "", "rejected", "tên chung, không phải thực thể"
        noted = normalize_name(strip_name_note(text))
        tried = set()
        for candidate, rule in ((key, "khớp tên"), (stripped, "bỏ danh xưng"), (noted, "bỏ ghi chú sau tên"), (TITLE.sub("", noted), "bỏ ghi chú và danh xưng")):
            if not candidate or candidate in tried:
                continue
            tried.add(candidate)
            entity_id, note = self._lookup(etype, candidate)
            if entity_id:
                return entity_id, "accepted", ", ".join(x for x in (rule, note) if x)
            if note:
                return "", "", note
        if etype == "Show":
            entity_id, rule = _pick_season(key, self.doc_years.get(document_id, ""), self.series)
            if entity_id:
                return entity_id, "accepted", rule
            if self.series.get(_base(key)):
                return "", "", "show nhiều mùa, không xác định được mùa"
            return "", "", "show ngoài seeds/shows.csv, cần thêm vào shows.csv hoặc link_aliases.csv"
        if noted != key:
            return "", "", "tên kèm ghi chú nhưng không khớp ai"
        if stripped != key:
            return "", "", "có danh xưng nhưng không khớp ai"
        if len(key.split()) == 1 and len(key) <= 4:
            return "", "", "tên một chữ quá ngắn"
        if etype not in NEW_TYPES and not (etype == "Event" and MUSIC_EVENT.search(key)):
            return "", "", f"{etype} mới, cần người duyệt"
        if etype == "Group" and NOT_GROUP.match(key):
            return "", "", "đội tuyển/đội tạm, không phải nhóm nhạc"
        conflict = self.types_of.get(key, set()) - {etype}
        # Person trùng tên nút Song thường do tiêu đề YouTube "CA SĨ - BÀI" bị bóc sai ở GĐ1, nên vẫn tạo Person.
        if conflict and etype != "Person":
            return "", "", f"tên đã có trong đồ thị với loại {'/'.join(sorted(conflict))}"
        if self.doc_freq.get((etype, key), 0) < 2:
            return "", "", "thực thể mới chỉ có trong 1 bài"
        return "", "accepted_new", "thực thể mới, có trong ≥2 bài"

    def entity_type(self, entity_id: str) -> str:
        return self.by_id.get(entity_id, {}).get("entity_type", "")


def _documents() -> tuple[dict[str, str], dict[str, str]]:
    texts, years = {}, {}
    for path in (stage2.READY, stage2.LIVE_READY, stage2.LIVE_YOUTUBE):
        for r in stage2._read_csv(path):
            doc_id = r.get("document_id", "")
            texts[doc_id] = r.get("body_text") or r.get("content") or ""
            year = re.match(r"\d{4}", r.get("published_at_iso") or r.get("published_at") or "")
            years[doc_id] = year.group(0) if year else ""
    return texts, years


def _mention_spans() -> dict[tuple[str, str], tuple[int, int]]:
    spans = {}
    if not stage2.EXTRACTIONS.exists():
        return spans
    for line in stage2.EXTRACTIONS.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            for m in row.get("entities", []):
                if isinstance(m.get("start"), int) and isinstance(m.get("end"), int):
                    spans[(row["document_id"], m["mention_id"])] = (m["start"], m["end"])
    return spans


class Sentences:
    """Câu gốc chứa cả hai mention; SLM hay trả evidence là một mảnh ngắn ("sản xuất âm nhạc") không còn tên hai đầu."""

    def __init__(self, texts: dict[str, str], spans: dict[tuple[str, str], tuple[int, int]]):
        self.texts, self.spans, self.cache = texts, spans, {}

    def _split(self, doc_id: str) -> list[tuple[int, int, str]]:
        if doc_id not in self.cache:
            self.cache[doc_id] = split_sentences(self.texts.get(doc_id, ""))
        return self.cache[doc_id]

    def of(self, row: dict) -> str:
        doc_id, text = row["document_id"], self.texts.get(row["document_id"], "")
        spans = [self.spans.get((doc_id, row[k])) for k in ("head_mention_id", "tail_mention_id")]
        if not text or None in spans:
            start = text.find(row.get("evidence", "")) if text and row.get("evidence") else -1
            if start < 0:
                return row.get("evidence", "")
            spans = [(start, start + len(row["evidence"]))]
        lo, hi = min(s for s, _ in spans), max(e for _, e in spans)
        hit = [(s, e) for s, e, _ in self._split(doc_id) if s < hi and e > lo]
        if not hit:
            return row.get("evidence", "")
        return text[hit[0][0]:hit[-1][1]].strip()


def _baseline_roles() -> tuple[set[tuple[str, str]], set[tuple[str, str]], set[frozenset]]:
    judges, contestants, collabs = set(), set(), set()
    for r in stage2._read_csv(stage2.RELATIONS):
        s, t = r["source_entity_id"], r["target_entity_id"]
        if r["relation_type"] == "JUDGE_ON":
            judges.add((s, t))
        elif r["relation_type"] == "CONTESTANT_ON":
            contestants.add((s, t))
        elif r["relation_type"] == "COLLABORATED_WITH":
            collabs.add(frozenset((s, t)))
    return judges, contestants, collabs


def _machine(row: dict) -> bool:
    reviewer = row.get("reviewed_by", "").strip()
    return not reviewer or reviewer.startswith(AUTO_PREFIX)


def _resolve_conflicts(candidates: list[tuple[dict, str, str]], show_names: dict[str, str]) -> Counter:
    """Cổng C3: luật giữa các cạnh. candidates là (row, head_id, tail_id) đã qua cổng từ khóa."""
    judges, contestants, collabs = _baseline_roles()
    docs = defaultdict(set)
    for row, h, t in candidates:
        docs[(row["relation_type"], h, t)].add(row["document_id"])
    collabs |= {frozenset((h, t)) for (rt, h, t) in docs if rt == "COLLABORATED_WITH"}
    reasons = Counter()

    def drop(row, reason):
        row.update(decision="rejected", decision_note=f"tự loại (C3): {reason}")
        reasons[f"loại C3: {reason}"] += 1

    for row, h, t in candidates:
        rt = row["relation_type"]
        if rt == "CONTESTANT_ON":
            if not COMPETITION.search(show_names.get(t, "")):
                drop(row, "show không phải cuộc thi")
            elif (h, t) in judges:
                drop(row, "đã là HLV/giám khảo của show này (GĐ1)")
            elif ("JUDGE_ON", h, t) in docs and len(docs[("JUDGE_ON", h, t)]) >= len(docs[(rt, h, t)]):
                drop(row, "vừa thí sinh vừa giám khảo, bên giám khảo không ít bài hơn")
        elif rt == "JUDGE_ON":
            if (h, t) in contestants:
                drop(row, "đã là thí sinh của show này (GĐ1)")
            elif ("CONTESTANT_ON", h, t) in docs and len(docs[("CONTESTANT_ON", h, t)]) >= len(docs[(rt, h, t)]):
                drop(row, "vừa giám khảo vừa thí sinh, bên thí sinh không ít bài hơn")
        elif rt == "DISPUTED_WITH" and frozenset((h, t)) in collabs and not strong_dispute(row.get("evidence_sentence", "")):
            drop(row, "cặp đã hợp tác, câu không có từ mâu thuẫn mạnh")
    return reasons


def run(dry_run: bool = False) -> dict[str, int]:
    link_rows = stage2._read_csv(stage2.LINK_REVIEW)
    relation_rows = stage2._read_csv(stage2.RELATION_REVIEW)
    if not link_rows:
        raise FileNotFoundError(f"Chưa có {stage2.LINK_REVIEW}; chạy `stage2 link` trước")
    texts, years = _documents()
    resolver = Resolver(link_rows, years)
    sentences = Sentences(texts, _mention_spans())
    now = datetime.now(timezone(timedelta(hours=7))).isoformat(timespec="seconds")
    mention_rule, report = Counter(), Counter()
    by_mention = {}
    for row in link_rows:
        by_mention[(row["document_id"], row["mention_id"])] = row
        if not _machine(row):
            mention_rule["giữ quyết định của người duyệt"] += 1
            continue
        # Mọi liên kết máy (khớp tên của `stage2 link`, auto-link cũ) đều tính lại theo luật hiện hành.
        entity_id, decision, rule = resolver.resolve(row["mention"], row["entity_type"], row["document_id"])
        mention_rule[f"{decision or 'chờ duyệt'}: {rule}"] += 1
        report[(row["entity_type"], row["mention"], decision or "chờ duyệt", rule, entity_id)] += 1
        row.update(linked_entity_id=entity_id, decision=decision, reviewed_by=REVIEWER if decision else "", reviewed_at=now if decision else "", decision_note=rule)

    def endpoint(mention: dict) -> tuple[str, str]:
        if mention.get("decision", "").lower() == "rejected":
            return "", ""
        if mention.get("linked_entity_id"):
            return mention["linked_entity_id"], resolver.entity_type(mention["linked_entity_id"]) or mention["entity_type"]
        if mention.get("decision", "").lower() == "accepted_new":
            etype = mention["entity_type"]
            return stage2._stable_id(stage2.PREFIX[etype], f"{etype}:{normalize_name(mention['mention'])}"), etype
        return "", ""

    relation_rule = Counter()
    candidates = []
    for row in relation_rows:
        if not _machine(row):
            relation_rule["giữ quyết định của người duyệt"] += 1
            continue
        row.update(decision="", reviewed_by="", reviewed_at="", decision_note="", head_entity_id="", tail_entity_id="")
        (head_id, head_type), (tail_id, tail_type) = (endpoint(by_mention.get((row["document_id"], row[k]), {})) for k in ("head_mention_id", "tail_mention_id"))
        if not head_id or not tail_id:
            relation_rule["chờ: còn đầu chưa liên kết"] += 1
            continue
        if head_id == tail_id:
            relation_rule["bỏ qua: hai đầu cùng một thực thể"] += 1
            continue
        if not fits_signature(row["relation_type"], head_type, tail_type):
            relation_rule["bỏ qua: sai kiểu nút sau liên kết"] += 1
            continue
        row["evidence_sentence"] = sentences.of(row)
        row.update(head_entity_id=head_id, tail_entity_id=tail_id, reviewed_by=REVIEWER, reviewed_at=now)
        reason = cue_check(row["relation_type"], row["evidence_sentence"])
        if reason:
            row.update(decision="rejected", decision_note=f"tự loại (C2): {reason}")
            relation_rule[f"loại C2 {row['relation_type']}"] += 1
            continue
        row.update(decision="accepted", decision_note="tự duyệt: qua liên kết, từ khóa và luật mâu thuẫn")
        candidates.append((row, head_id, tail_id))
    show_names = {eid: e.get("canonical_name", "") for eid, e in resolver.by_id.items() if e.get("entity_type") in {"Show", "Event"}}
    relation_rule.update(_resolve_conflicts(candidates, show_names))
    relation_rule["tự duyệt accepted"] = sum(row["decision"] == "accepted" for row, _, _ in candidates)

    report_path = stage2.MODEL_DIR / "link_assist_report.csv"
    stage2._write_csv(report_path, [
        {"entity_type": t, "mention": m, "decision": d, "rule": r, "linked_entity_id": e,
         "linked_name": resolver.by_id.get(e, {}).get("canonical_name", ""), "n_mentions": n}
        for (t, m, d, r, e), n in report.most_common()])
    accepted = [row for row in relation_rows if row.get("decision") == "accepted"]
    by_type = Counter(row["relation_type"] for row in accepted)
    if not dry_run:
        stage2._write_csv(stage2.LINK_REVIEW, link_rows)
        stage2._write_csv(stage2.RELATION_REVIEW, relation_rows)
    print("Mention:")
    for k, v in mention_rule.most_common():
        print(f"  {v:>6}  {k}")
    print("Quan hệ:")
    for k, v in relation_rule.most_common():
        print(f"  {v:>6}  {k}")
    print("Quan hệ được nhận theo loại: " + ", ".join(f"{k} {v}" for k, v in by_type.most_common()))
    print(f"Bảng chi tiết: {report_path}" + ("  (dry-run: chưa ghi bảng duyệt)" if dry_run else f"; đã ghi {stage2.LINK_REVIEW.name}, {stage2.RELATION_REVIEW.name}"))
    return dict(relation_rule)
