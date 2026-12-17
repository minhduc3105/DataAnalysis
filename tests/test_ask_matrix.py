"""Generated component regression cases. These are not human-labeled quality estimates."""
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from crawler import ask_operations as ops, guardrails, query_understanding as qu

ARTISTS = ["MCK", "Bùi Công Nam", "tlinh", "Sơn.K", "Nguyễn Văn Chung",
           "Orange", "LYHAN", "Mason Nguyễn", "Erik", "SOOBIN"]


def matrix():
    for i, name in enumerate(ARTISTS):
        peer = ARTISTS[(i+1) % len(ARTISTS)]
        for template in ("Hoạt động mới nhất của {}", "{} đang làm gì gần đây", "{} dạo này có gì mới",
                         "Có gì mới ở {} không", "{} mới có hoạt động gì", "Dạo này {} làm gì",
                         "{} gần đây thế nào rồi", "Tình hình {} hiện nay", "hoat dong gan day cua {}",
                         "Gần đây {} có động tĩnh gì", "{} gần đây có làm gì không", "Trong graph, {} có gì mới"):
            yield "activity", template.format(name), "activity"
        for variant in (name, name.upper(), name.lower(), guardrails.folded(name), "nghệ sĩ " + name):
            yield "entity", f"{variant} trình bày bài nào?", name
        for month in (1, 2, 4, 9, 10, 12):
            yield "calendar", f"{name} hoạt động gì trong tháng {month} năm 2024?", month
        for template, op in [
                ("{} có mấy bài", "count_works"), ("Đếm số ca khúc {} trình bày", "count_works"),
                ("{} có bao nhiêu bài hát", "count_works"), ("{} có bao nhiêu cộng sự", "partners"),
                ("{} và "+peer+" ai có nhiều bài hơn", "compare_works"),
                ("{} hợp tác nhiều nhất với ai", "most_shared")]:
            yield "counts", template.format(name), op
        for suffix, op in [("có mấy bài chung", "count_works"), ("liên quan thế nào", "connection"),
                           ("có quan hệ gì với nhau", "connection"), ("cùng trình bày bao nhiêu ca khúc", "count_works"),
                           ("có gì chung", "connection")]:
            yield "relation", f"{name} và {peer} {suffix}", op
        for template, valid in [("{} vừa phát hành MV Ánh Sáng.", True), ("{} biểu diễn tại Hà Nội.", True),
                                ("{} không biểu diễn tại Hà Nội.", False), ("{} sẽ ra mắt ca khúc A.", False),
                                ("Bài hát vượt thành tích của {}.", False), ("Có tin đồn {} ra mắt MV mới.", False)]:
            yield "press", template.format(name), (name, valid)
        for q, op in [("Bài mới nhất?", "latest"), ("MV gần nhất?", "latest"),
                      ("Hoạt động mới nhất?", "activity"), ("Bài mới nhất thì sao?", "latest")]:
            yield "context", q, (name, op)
        for title in ("Dễ", "Cảm Ơn", "HERMOSA"):
            yield "exclusion", f"{name} hát bài nào khác ngoài {title}?", (name, title)
        for q in ("{} có bao nhiêu bài hát", "Đếm số bài {} trình bày", "{} có mấy bài"):
            yield "missing", q.format(name)+" năm 1999", name


class AskMatrix(unittest.TestCase):
    def test_matrix(self):
        from calendar import monthrange
        cases = list(matrix())
        self.assertEqual(len(cases), 500)
        body = SimpleNamespace(page=1, date_from=None, date_to=None, relation_types=None, context_artist_ids=["A"])
        for kind, question, expected in cases:
            with self.subTest(kind=kind, question=question, expected=expected):
                value = guardrails.folded(question).strip(" ?!.")
                if kind == "press":
                    self.assertEqual(bool(ops.direct_statement(question, expected[0])), expected[1])
                elif kind == "calendar":
                    start, end = qu.calendar_window(value, date(2026,12,17))
                    self.assertEqual((start, end), (date(2024, expected, 1), date(2024, expected, monthrange(2024,expected)[1])))
                elif kind == "entity":
                    from crawler import retrieval
                    row = dict(id="A", type="Person", name=expected, names=[retrieval._name_key(expected)])
                    groups = retrieval._mention_groups([(retrieval._name_key(expected), row)], question)
                    self.assertTrue(any("A" in g for g in groups))
                elif kind == "context":
                    name, operation = expected
                    artist = dict(name=name, id="A", type="Person")
                    session = SimpleNamespace(run=lambda *a,**kw: [artist])
                    with patch.object(ops, "credits", return_value=[]) as get, patch.object(ops, "press_activity", return_value=None):
                        result = ops.respond(session, body, question, [], None)
                        self.assertEqual(result["query_analysis"]["operation"], operation)
                        self.assertEqual(get.call_args.args[1], "A")
                elif kind in ("exclusion", "missing"):
                    name = expected[0] if kind == "exclusion" else expected
                    artist = dict(name=name, id="A", type="Person")
                    seeds = [artist]
                    rows = []
                    if kind == "exclusion":
                        seeds.append(dict(name=expected[1], id="S", type="Song"))
                        rows.append(dict(target="S"))
                    with patch.object(ops,"credits",return_value=rows) as get:
                        result = ops.respond(None, body, question, seeds, None)
                        get.assert_called_once()
                        self.assertEqual(result["status"], "insufficient_evidence")
                        self.assertEqual(result["source_ids"], [])
                else:
                    self.assertEqual(ops.operation(value), expected)
