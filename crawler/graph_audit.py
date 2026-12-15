"""Soát chất lượng cạnh trên Neo4j: các chỉ số lỗi đã biết và mẫu cạnh phân tầng để gán nhãn đúng/sai."""
from __future__ import annotations

import itertools
import unicodedata
from collections import defaultdict

import networkx as nx
import pandas as pd

from .analysis import OUT
from .common import normalize_name, now_iso
from .edge_rules import MIN_SOFT_DOCUMENTS, SOFT_TYPES, has_proper_name, is_role_noun, show_out_of_scope
from .graph import COMPETITION
from .graphdb import connect

SAMPLE = OUT / "edge_audit_sample.csv"
SAMPLE_STAGE2 = OUT / "edge_audit_sample_stage2.csv"
HISTORY = OUT / "graph_audit.csv"
SEED = 42
TRUE_LABELS = {"dung", "đúng", "1", "true", "x"}
FALSE_LABELS = {"sai", "0", "false"}


def _load(session) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    ents = pd.DataFrame(session.run("""
        MATCH (n:Entity) RETURN n.entity_id AS id, [l IN labels(n) WHERE l <> 'Entity'][0] AS type, n.name AS name,
               coalesce(n.aliases, []) AS aliases, coalesce(n.stage2_created, false) AS stage2_created
    """).data())
    rels = pd.DataFrame(session.run("""
        MATCH (a:Entity)-[r]->(b:Entity)
        RETURN r.relation_id AS rid, type(r) AS t, a.entity_id AS a, b.entity_id AS b, coalesce(r.stage2, false) AS stage2,
               coalesce(r.n_documents, 0) AS n_documents
    """).data())
    ev = pd.DataFrame(session.run("""
        MATCH (e:Evidence)-[:FROM_DOCUMENT]->(d:Document)
        RETURN e.relation_id AS rid, e.quote AS quote, d.document_id AS doc, d.title AS title, d.url AS url
    """).data())
    return ents, rels, ev


def _has(names: set[str], texts: list[str]) -> bool:
    return any(f" {n} " in f" {t} " for n in names for t in texts)


def metrics(ents: pd.DataFrame, rels: pd.DataFrame, ev: pd.DataFrame) -> tuple[dict, pd.DataFrame]:
    name = dict(zip(ents.id, ents.name))
    etype = dict(zip(ents.id, ents.type))
    names = {r.id: {k for k in (normalize_name(x) for x in [r.name, *r.aliases]) if len(k) >= 2} for r in ents.itertuples()}
    rels = rels.copy()
    rels["tier"] = [
        "C" if s and t in SOFT_TYPES and n < MIN_SOFT_DOCUMENTS else ("B" if s else "A")
        for s, t, n in zip(rels.stage2, rels.t, rels.n_documents)
    ]
    quotes = ev.assign(q=ev.quote.fillna("").map(normalize_name)).groupby("rid").q.apply(list).to_dict()
    stage2 = rels[rels.stage2]
    missing_name = sum(not (_has(names[a], quotes.get(r, [])) and _has(names[b], quotes.get(r, []))) for r, a, b in zip(stage2.rid, stage2.a, stage2.b))

    people = ents[ents.type.isin(["Person", "Group"])]
    shows = ents[ents.type.isin(["Show", "Event"])]
    keys = shows.name.map(normalize_name)
    pair = lambda t: {frozenset(x) for x in zip(rels[rels.t == t].a, rels[rels.t == t].b)}
    judge_contestant = set(zip(rels[rels.t == "JUDGE_ON"].a, rels[rels.t == "JUDGE_ON"].b)) & set(zip(rels[rels.t == "CONTESTANT_ON"].a, rels[rels.t == "CONTESTANT_ON"].b))
    contestant = rels[rels.t == "CONTESTANT_ON"]
    composers = rels[rels.t == "COMPOSED"].groupby("b").a.nunique()
    labels = rels[rels.t == "RELEASED_BY"].groupby("a").b.nunique()
    dup_people = people.assign(k=people.name.map(lambda s: normalize_name(s).replace(" ", ""))).groupby("k").id.nunique()

    docs_of = ev.groupby("rid").doc.apply(set).to_dict()
    split = 0
    for _, grp in rels[rels.t.isin(["PERFORMED", "FEATURED_ON", "COMPOSED", "PRODUCED"])].groupby("b"):
        by_person = defaultdict(set)
        for rid, a in zip(grp.rid, grp.a):
            by_person[a] |= docs_of.get(rid, set())
        if len(by_person) < 2:
            continue
        g = nx.Graph()
        g.add_nodes_from(by_person)
        g.add_edges_from((x, y) for x, y in itertools.combinations(by_person, 2) if by_person[x] & by_person[y])
        split += nx.number_connected_components(g) >= 2

    out = {
        "audited_at": now_iso(),
        "entities": len(ents), "relations": len(rels), "relations_stage2": int(rels.stage2.sum()),
        "tier_A": int((rels.tier == "A").sum()), "tier_B": int((rels.tier == "B").sum()), "tier_C": int((rels.tier == "C").sum()),
        "stage2_quote_missing_endpoint": int(missing_name),
        "stage2_quote_missing_endpoint_pct": round(missing_name / len(stage2), 4) if len(stage2) else 0,
        "generic_people": int(people.name.map(lambda s: is_role_noun(normalize_name(s))).sum()),
        "duplicate_people_names": int((dup_people > 1).sum()),
        "stage2_show_event_nodes": int(shows.stage2_created.sum()),
        "out_of_scope_show_event": int(keys.map(show_out_of_scope).sum()),
        "generic_show_event": int((~keys.map(has_proper_name)).sum()),
        "judge_and_contestant_same_show": len(judge_contestant),
        "contestant_on_non_competition": int((~contestant.b.map(lambda s: bool(COMPETITION.search(name.get(s, ""))))).sum()),
        "collab_and_dispute_same_pair": len(pair("COLLABORATED_WITH") & pair("DISPUTED_WITH")),
        "songs_ge3_composers": int((composers >= 3).sum()),
        "songs_ge3_labels": int((labels >= 3).sum()),
        "songs_people_from_disjoint_documents": int(split),
        "duplicate_edges": int(rels.duplicated(["t", "a", "b"]).sum()),
    }
    for t, n in rels.groupby(["t", "tier"]).size().items():
        out[f"edges_{t[0]}_{t[1]}"] = int(n)
    rels["head"], rels["tail"] = rels.a.map(name), rels.b.map(name)
    rels["head_type"], rels["tail_type"] = rels.a.map(etype), rels.b.map(etype)
    return out, rels


def _sample(rels: pd.DataFrame, ev: pd.DataFrame, n: int) -> pd.DataFrame:
    rels = rels.assign(source=rels.stage2.map({True: "stage2", False: "GĐ1"}))
    strata = rels.groupby(["source", "t"])
    sizes = strata.size()
    # Phân bổ theo căn bậc hai cỡ tầng: loại hiếm (DISPUTED, JUDGE) vẫn có mặt mà không lấn loại phổ biến.
    weight = sizes ** 0.5
    quota = (weight / weight.sum() * n).round().clip(lower=1).astype(int)
    picked = pd.concat([g.sample(min(len(g), quota[k]), random_state=SEED) for k, g in strata])
    # Cỡ tầng lúc lấy mẫu: precision tính lại theo đúng đồ thị đã lấy mẫu dù sau đó đồ thị đổi.
    picked["stratum_size"] = [int(sizes[(s, t)]) for s, t in zip(picked.source, picked.t)]
    first = ev.drop_duplicates("rid").set_index("rid")
    picked["quote"] = picked.rid.map(first.quote)
    picked["title"] = picked.rid.map(first.title)
    picked["url"] = picked.rid.map(first.url)
    picked["label_huy"], picked["note"] = "", ""
    cols = ["rid", "source", "tier", "t", "head", "head_type", "tail", "tail_type", "n_documents", "stratum_size", "quote", "title", "url",
            "label_huy", "note"]
    return picked[cols].rename(columns={"rid": "relation_id", "t": "relation_type"}).sort_values(["source", "relation_type"])


def _stratum_sizes() -> pd.Series:
    driver = connect()
    try:
        with driver.session() as session:
            rows = session.run("MATCH (:Entity)-[r]->(:Entity) RETURN coalesce(r.stage2, false) AS stage2, type(r) AS t, count(*) AS n").data()
    finally:
        driver.close()
    return pd.Series({("stage2" if r["stage2"] else "GĐ1", r["t"]): r["n"] for r in rows})


def _estimate(df: pd.DataFrame) -> tuple[float, float, float, int]:
    """Precision có trọng số theo cỡ tầng và khoảng tin cậy 95% (xấp xỉ chuẩn)."""
    g = df.groupby(["source", "relation_type"]).agg(x=("ok", "sum"), n=("ok", "size"), N=("stratum_size", "first"))
    w = g.N / g.N.sum()
    p = (w * g.x / g.n).sum()
    # Cộng 0.5/1 khi tính phương sai để tầng toàn đúng/toàn sai không cho khoảng tin cậy rỗng.
    pv = (g.x + 0.5) / (g.n + 1)
    se = ((w ** 2) * pv * (1 - pv) / g.n).sum() ** 0.5
    return float(p), float(max(0, p - 1.96 * se)), float(min(1, p + 1.96 * se)), int(g.N.sum())


def precision(label_column: str = "label_huy") -> dict:
    out = {}
    for path in (SAMPLE, SAMPLE_STAGE2):
        if not path.exists():
            continue
        df = pd.read_csv(path, encoding="utf-8-sig")
        if label_column not in df:
            print(f"{path.name}: không có cột {label_column}")
            continue
        lab = df[label_column].fillna("").astype(str).map(lambda s: unicodedata.normalize("NFC", s).strip().casefold())
        # Chỉ xét chữ đầu: "đúng nhưng thiếu" vẫn là đúng.
        head = lab.str.split().str[0].fillna("")
        df["ok"] = head.map(lambda s: 1 if s in TRUE_LABELS else (0 if s in FALSE_LABELS else None))
        labelled = df[df.ok.notna()].copy()
        print(f"\n== {path.name}: đã gán {len(labelled)}/{len(df)} cạnh (cột {label_column}; nhãn khác dung/sai bị bỏ qua)")
        if labelled.empty:
            continue
        if "stratum_size" not in labelled:
            sizes = _stratum_sizes()
            labelled["stratum_size"] = [int(sizes.get((s, t), 0)) for s, t in zip(labelled.source, labelled.relation_type)]
        labelled["ok"] = labelled.ok.astype(int)
        result = {}
        for name, part in [("tất cả", labelled), *labelled.groupby("source")]:
            p, lo, hi, N = _estimate(part)
            raw = f"{part.ok.sum()}/{len(part)}"
            print(f"  {str(name):<8} thô {raw:<7} có trọng số {p:.3f}  [95%: {lo:.3f}–{hi:.3f}]  trên {N} cạnh")
            result[str(name)] = {"raw": raw, "precision": round(p, 4), "ci95": [round(lo, 4), round(hi, 4)], "edges": N}
        # Tầng lấy mẫu là (nguồn, loại) nên không có cỡ tầng riêng cho tier: chỉ báo số thô.
        print("  theo tier (thô): " + ", ".join(f"{t} {int(g.ok.sum())}/{len(g)}" for t, g in labelled.groupby("tier")))
        by_type = labelled.groupby(["source", "relation_type"]).ok.agg(["sum", "size"])
        print("  theo loại: " + ", ".join(f"{s}/{t} {int(r['sum'])}/{int(r['size'])}" for (s, t), r in by_type.iterrows()))
        out[path.name] = result
    if not out:
        print("Chưa có file mẫu nào có nhãn; chạy `neo4j audit` rồi gán nhãn cột label_huy")
    return out


def run(sample: int = 100, force: bool = False, scope: str = "all") -> dict:
    driver = connect()
    try:
        with driver.session() as session:
            ents, rels, ev = _load(session)
    finally:
        driver.close()
    result, rels = metrics(ents, rels, ev)
    OUT.mkdir(parents=True, exist_ok=True)
    history = pd.read_csv(HISTORY, encoding="utf-8-sig") if HISTORY.exists() else pd.DataFrame()
    pd.concat([history, pd.DataFrame([result])], ignore_index=True).to_csv(HISTORY, index=False, encoding="utf-8-sig")
    width = max(len(k) for k in result)
    for k, v in result.items():
        if not k.startswith("edges_"):
            print(f"  {k:<{width}}  {v}")
    print(f"Đã nối thêm một dòng vào {HISTORY}")
    if sample:
        path = SAMPLE_STAGE2 if scope == "stage2" else SAMPLE
        pool = rels[rels.stage2] if scope == "stage2" else rels
        if path.exists() and not force:
            print(f"Giữ nguyên {path} (đã có, có thể đang gán nhãn); thêm --force để lấy mẫu mới")
        else:
            _sample(pool, ev, sample).to_csv(path, index=False, encoding="utf-8-sig")
            print(f"Mẫu {sample} cạnh để gán nhãn (cột label_huy: dung/sai): {path}")
    return result
