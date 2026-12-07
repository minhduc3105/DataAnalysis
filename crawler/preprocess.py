import random
import re
from collections import Counter

import pandas as pd

from .config import INTERIM_DIR
from .gold import ARTICLES, GRAPH_DIR, SEED, _dictionary, _tokens, match_spans

OUT_DIR = INTERIM_DIR / "model_handoff" / "preprocess"
LIVE_ARTICLES = INTERIM_DIR / "web_live_documents.csv"
LIVE_ENTITIES = INTERIM_DIR / "web_live_document_entities.csv"
# Cùng ngưỡng với lúc lấy mẫu gold_sentences, để F1 benchmark đại diện cho đúng tập câu được gửi vào SLM.
MIN_LEN, MAX_LEN, MIN_KNOWN = 40, 400, 2
ARTIST_TYPES = {"Person", "Group"}
SECONDS_PER_SENTENCE = 6.7
ABBREVIATIONS = {"tp", "ths", "th.s", "ts", "pgs", "gs", "bs", "q", "p", "st", "mr", "mrs", "ms", "dr", "nxb"}
BOUNDARY = re.compile(r"\n|[.!?…]+[\"”’')\]]*(?=\s)|[.!?](?=[^\W\d_])")
INITIALS = re.compile(r"(?:[A-ZĐ]\.)*[A-ZĐ]")
# Mention từ điển vắt qua dấu câu là ghép nhầm hai tên: "Anh Tú (Nguyễn", "Quang, Nhật".
MENTION_CHARS = re.compile(r"[\w .'’&-]+")


def _is_boundary(text: str, start: int, m: re.Match) -> bool:
    if m.group() == "\n":
        return True
    if not text[m.end():m.end() + 1].isspace():
        # Bài cào về hay dính "quốc tế.Và": chỉ tách khi chữ thường liền chữ hoa, tránh TP.HCM, v.v, Zing.vn.
        return text[m.start() - 1:m.start()].islower() and text[m.end()].isupper()
    rest = text[m.end():].lstrip()
    if rest and rest[0].islower():
        return False
    before = text[start:m.start()].split()
    word = before[-1].lstrip("(\"“‘'") if before else ""
    if m.group()[0] == "." and (word.casefold() in ABBREVIATIONS or INITIALS.fullmatch(word)):
        return False
    if m.group()[0] != "…" and not m.group().startswith(".."):
        return True
    segment = text[start:m.end()]
    # Ba chấm nằm trong lời trích chưa đóng ngoặc kép là ngắt giọng, chưa hết câu.
    return segment.count("“") <= segment.count("”") and segment.count('"') % 2 == 0


STYLIZED_TYPES = {"Person", "Group", "Company"}
# Âm tiết tiếng Việt bỏ dấu ("khang", "thanh") viết thường là từ thường, không phải nghệ danh.
VIET_SYLLABLE = re.compile(r"(ngh|ng|nh|ch|gh|gi|kh|ph|qu|th|tr|[bcdghklmnpqrstvx])?[aeiouy]{1,3}(ch|ng|nh|[cmnpt])?")


def stylized_lower(entities: pd.DataFrame, vocab: dict) -> frozenset:
    """Nghệ danh cố ý viết thường (tlinh, itsnk, monoX): một chữ, không dấu, ≥ 4 ký tự, có trong từ điển."""
    keys = set()
    for e in entities[entities.entity_type.isin(STYLIZED_TYPES)].itertuples():
        for name in [e.canonical_name, *e.aliases.split(" | ")]:
            name = name.strip()
            if name[:1].islower() and name.isascii() and len(name) >= 4 and re.fullmatch(r"\w+", name):
                key = (name.casefold(),)
                if key in vocab and not VIET_SYLLABLE.fullmatch(key[0]):
                    keys.add(key)
    return frozenset(keys)


def common_words(texts, vocab: dict, keep: frozenset = frozenset()) -> set[str]:
    """Tên một chữ mà trong kho bài viết thường gặp ở dạng chữ thường là từ thường (Trong, Còn, Khoa), không phải nghệ danh."""
    single = {k[0] for k in vocab if len(k) == 1 and k not in keep}
    lower, upper = Counter(), Counter()
    for text in texts:
        for w in re.findall(r"\w+", text):
            f = w.casefold()
            if f in single:
                (lower if w[0].islower() else upper)[f] += 1
    return {w for w in single if lower[w] > 0 and lower[w] >= upper[w]}


def mention_filter(common: set[str]):
    def reject(span: str, key: tuple[str, ...]) -> bool:
        return not MENTION_CHARS.fullmatch(span) or (len(key) == 1 and key[0] in common)
    return reject


def _append(out: list, text: str, start: int, end: int) -> None:
    piece = text[start:end]
    s = start + len(piece) - len(piece.lstrip())
    e = start + len(piece.rstrip())
    if e > s:
        out.append((s, e, text[s:e]))


def split_sentences(text: str) -> list[tuple[int, int, str]]:
    out, start = [], 0
    for m in BOUNDARY.finditer(text):
        if _is_boundary(text, start, m):
            _append(out, text, start, m.end())
            start = m.end()
    _append(out, text, start, len(text))
    return out


def preprocess_document(document_id: str, text: str, vocab: dict, reject=None, allow_lower: frozenset = frozenset(), min_known: int = MIN_KNOWN, max_len: int = MAX_LEN) -> tuple[list[dict], list[dict]]:
    sentences, mentions = [], []
    for i, (s, e, sentence) in enumerate(split_sentences(text), 1):
        sid = f"{document_id}:s{i:04d}"
        hits = match_spans(sentence, vocab, reject, allow_lower)
        known = {hit for _, _, hit in hits}
        sentences.append({
            "document_id": document_id, "sentence_id": sid, "start": s, "end": e, "sentence": sentence,
            "n_known": len(known), "has_artist": any(t in ARTIST_TYPES for _, t in known),
            "is_candidate": MIN_LEN <= len(sentence) <= max_len and len(known) >= min_known and any(t in ARTIST_TYPES for _, t in known),
        })
        for ms, me, (canonical, etype) in hits:
            mentions.append({
                "mention_id": f"{document_id}:d{len(mentions) + 1:04d}", "document_id": document_id, "sentence_id": sid,
                "start": s + ms, "end": s + me, "text": text[s + ms : s + me], "canonical_name": canonical, "type": etype,
            })
    return sentences, mentions


def check_offsets(texts: dict[str, str], sentences: pd.DataFrame, mentions: pd.DataFrame) -> list[str]:
    errors = [f"{r.sentence_id}: text[start:end] khác sentence" for r in sentences.itertuples() if texts[r.document_id][r.start : r.end] != r.sentence]
    errors += [f"{r.mention_id}: text[start:end] khác mention" for r in mentions.itertuples() if texts[r.document_id][r.start : r.end] != r.text]
    return errors


def load_articles(docs: int | None = None, seed: int = SEED, recent: int | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Trả (bài được chọn, toàn bộ bài); toàn bộ bài cần để đếm từ thường. recent: N bài có ngày đăng mới nhất."""
    articles = pd.read_csv(ARTICLES, encoding="utf-8-sig", dtype=str).fillna("")
    articles["text"] = articles.body_text.where(articles.body_text != "", articles.content)
    if recent:
        dated = articles[articles.published_at_iso != ""]
        chosen = dated.sort_values(["published_at_iso", "document_id"], ascending=[False, True]).head(recent)
    elif docs:
        chosen = articles.loc[sorted(random.Random(seed).sample(list(articles.index), docs))]
    else:
        chosen = articles
    return chosen, articles


def load_live_articles(docs: int | None = None, focus_ids: set[str] | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Đọc bài báo luồng live (`web_live_documents.csv`) và ghép thêm kho bài nghiên cứu để tính từ thường ổn định."""
    empty_cols = ["document_id", "text", "published_at_iso"]
    if LIVE_ARTICLES.exists():
        live = pd.read_csv(LIVE_ARTICLES, encoding="utf-8-sig", dtype=str).fillna("")
    else:
        live = pd.DataFrame(columns=empty_cols)
    if not live.empty:
        body = live["body_text"] if "body_text" in live.columns else pd.Series([""] * len(live), index=live.index)
        content = live["content"] if "content" in live.columns else pd.Series([""] * len(live), index=live.index)
        lead = live["article_lead"] if "article_lead" in live.columns else pd.Series([""] * len(live), index=live.index)
        title = live["title"] if "title" in live.columns else pd.Series([""] * len(live), index=live.index)
        live["text"] = body.where(body != "", content).where(lambda s: s != "", lead).where(lambda s: s != "", title)
        if "published_at_iso" not in live.columns:
            live["published_at_iso"] = live.get("published_at", "")
        else:
            pub = live["published_at"] if "published_at" in live.columns else ""
            live["published_at_iso"] = live["published_at_iso"].where(live["published_at_iso"] != "", pub)
        if focus_ids:
            linked_docs: set[str] = set()
            if LIVE_ENTITIES.exists():
                links = pd.read_csv(LIVE_ENTITIES, encoding="utf-8-sig", dtype=str).fillna("")
                if not links.empty and {"document_id", "entity_id"} <= set(links.columns):
                    linked_docs = set(links.loc[links.entity_id.isin(focus_ids), "document_id"])

            def _is_focus_row(row) -> bool:
                if row.get("document_id", "") in linked_docs:
                    return True
                ids = set(re.split(r"[,|]", f"{row.get('query_entity_ids', '')},{row.get('seed_ids', '')}"))
                return bool(ids & focus_ids)

            live = live[live.apply(_is_focus_row, axis=1)].copy()
        live = live[live["text"].str.strip() != ""].sort_values(["published_at_iso", "document_id"], ascending=[False, True])
    chosen = live.head(docs) if docs else live
    if ARTICLES.exists():
        base = pd.read_csv(ARTICLES, encoding="utf-8-sig", dtype=str).fillna("")
        base["text"] = base["body_text"].where(base["body_text"] != "", base["content"])
        everything = pd.concat([base[["document_id", "text"]], live[["document_id", "text"]]], ignore_index=True)
    else:
        everything = live[["document_id", "text"]] if not live.empty else pd.DataFrame(columns=["document_id", "text"])
    return chosen, everything


def load_dictionary(all_texts) -> tuple[dict, object, frozenset, set[str]]:
    vocab = _dictionary()
    entities = pd.read_csv(GRAPH_DIR / "entities.csv", encoding="utf-8-sig", dtype=str).fillna("")
    allow_lower = stylized_lower(entities, vocab)
    common = common_words(all_texts, vocab, allow_lower)
    return vocab, mention_filter(common), allow_lower, common


def run(docs: int | None = None, seed: int = SEED) -> None:
    articles, everything = load_articles(docs, seed)
    vocab, reject, allow_lower, common = load_dictionary(everything.text)
    sentences, mentions = [], []
    for a in articles.itertuples():
        s, m = preprocess_document(a.document_id, a.text, vocab, reject, allow_lower)
        sentences += s
        mentions += m
    sdf, mdf = pd.DataFrame(sentences), pd.DataFrame(mentions)
    errors = check_offsets(dict(zip(articles.document_id, articles.text)), sdf, mdf)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    tag = f"sample{docs}" if docs else "all"
    for df, name in [(sdf, f"sentences_{tag}.csv"), (mdf, f"mentions_{tag}.csv")]:
        try:
            df.to_csv(OUT_DIR / name, index=False, encoding="utf-8-sig")
        except PermissionError:
            raise SystemExit(f"Không ghi được {OUT_DIR / name}: file đang mở trong Excel/chương trình khác, đóng lại rồi chạy lại.")
    n_cand = int(sdf.is_candidate.sum())
    print(f"{len(articles)} bài → {len(sdf)} câu, {len(mdf)} mention từ điển, {sdf.sentence.nunique()} câu khác nhau")
    print(f"Bỏ {len(common)} tên một chữ là từ thường: {', '.join(sorted(common))}")
    print(f"Nhận cả dạng viết thường cho {len(allow_lower)} nghệ danh cố ý viết thường: {', '.join(sorted(' '.join(k) for k in allow_lower))}")
    print(f"Vị trí đúng (text[start:end] == câu/mention): {len(sdf) + len(mdf) - len(errors)}/{len(sdf) + len(mdf)}")
    for err in errors[:10]:
        print("  LỖI", err)
    n_unique = sdf[sdf.is_candidate].sentence.nunique()
    print(f"Câu ứng viên gửi SLM ({MIN_LEN}–{MAX_LEN} ký tự, ≥{MIN_KNOWN} thực thể đã biết, có nghệ sĩ): {n_cand} ({n_cand / max(len(sdf), 1):.1%}), {n_unique} câu khác nhau")
    print(f"Ứng viên theo số thực thể đã biết: {sdf[sdf.is_candidate].n_known.clip(upper=5).value_counts().sort_index().to_dict()} (5 = từ 5 trở lên)")
    print(f"Ước tính qwen3:8b ở {SECONDS_PER_SENTENCE} s/câu: {n_unique * SECONDS_PER_SENTENCE / 3600:.1f} giờ (chỉ chạy câu khác nhau)")
    print(f"Đã ghi {OUT_DIR / f'sentences_{tag}.csv'} và mentions_{tag}.csv")
    if errors:
        raise SystemExit(1)
