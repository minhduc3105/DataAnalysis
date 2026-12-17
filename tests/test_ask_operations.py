import unittest
from datetime import date
from unittest.mock import patch

from crawler import ask_operations as ops, guardrails


class GraphOperationTests(unittest.TestCase):
    def test_activity_paraphrases_share_one_operation(self):
        for question in ("hoạt động mới nhất của mck", "MCK có hoạt động gì gần nhất?",
                         "hoat dong gan day nhat cua MCK", "MCK có hoạt động gì gần đây?",
                         "Dạo này Orange làm gì?", "Bùi Công Nam có gì mới?"):
            self.assertEqual(ops.operation(guardrails.folded(question)), "activity")

    def test_semantic_intent_can_select_a_computation(self):
        analysis = {"intents": ["NEWS"], "temporal": {"mode": "recent"}}
        self.assertEqual(ops.operation("mck co dong tinh gi the", analysis), "activity")
        self.assertIsNone(ops.operation("mck co ten that la gi", analysis))

    def test_newer_mention_cannot_replace_verified_credit(self):
        artist = {"id": "A", "name": "MCK"}
        mv = dict(doc="mv", published_at="2026-10-19", role="PERFORMED", target="song",
                  work="Nguyễn Văn Mười", kind="official_mv")
        news = dict(doc="article", published_at="2026-12-12", platform="web")
        with patch.object(ops, "credits", return_value=[mv, mv]), patch.object(ops, "mentions", return_value=[news]):
            text, sources = ops.activity(None, artist, ops.ACTIVITY, "2026-11-18", "2026-12-17", True, False)
        self.assertEqual(sources, [mv])
        self.assertIn("Nguyễn Văn Mười", text.splitlines()[0])
        self.assertIn("19/10/2026", text.splitlines()[0])
        self.assertNotIn("bài báo", text)
        self.assertIn("30 ngày gần nhất", text)

    def test_mentions_do_not_establish_activity(self):
        with patch.object(ops, "credits", return_value=[]), patch.object(ops, "mentions") as news:
            text, sources = ops.activity(None, {"id": "B", "name": "Orange"}, ops.ACTIVITY,
                                         "2026-11-18", "2026-12-17", True, False)
            news.assert_not_called()
        self.assertEqual(sources, [])
        self.assertIn("chưa có nguồn", text)
        self.assertEqual(ops.operation("bai bao nao nhac den mck gan day"), "mentions")

    def test_latest_paraphrases(self):
        for question in ("Bài hát mới nhất của MCK là gì?", "bai hat moi nhat cua mck trong graph nay la gi",
                         "MCK mới ra bài nào?", "Bài nào mới nhất?"):
            self.assertEqual(ops.operation(guardrails.folded(question)), "latest")
        self.assertIsNone(ops.operation("ai sang tac bai hat moi nhat cua mck"))

    def test_rehearsal_is_not_reported_as_a_completed_show(self):
        row = dict(doc="news", role="PERFORMED_AT", target="show", work="Concert",
                   published_at="2026-12-16", text="Orange tập luyện cho Concert")
        with patch.object(ops, "credits", return_value=[row]):
            text, _ = ops.activity(None, {"id": "A", "name": "Orange"}, ops.ACTIVITY,
                                   "2026-12-01", "2026-12-17", False, True)
        self.assertIn("tập luyện", text)
        self.assertNotIn("biểu diễn tại", text)

    @patch.object(ops, "social_period_end", return_value=date(2026, 12, 17))
    def test_thirty_calendar_days_and_explicit_filter(self, _):
        self.assertEqual(ops.period("gần đây", None, None, True), ("2026-11-18", "2026-12-17", True))
        self.assertEqual(ops.period("gần đây", "2026-12-01", "2026-12-09", True),
                         ("2026-12-01", "2026-12-09", False))

    def test_verified_date_precedes_later_upload_and_press_is_not_a_release(self):
        mv = dict(kind="official_mv", work="A", published_at="2026-10-19", release_date=None)
        press = dict(kind=None, platform="web", work="B", published_at="2026-12-02")
        text, evidence = ops.latest([press, mv], "MCK", "2026-12-17")
        self.assertEqual(evidence, [mv])
        self.assertIn("đăng ngày 19/10/2026", text)
        older = dict(mv, work="C", release_date="2026-09-30", published_at="2026-10-01")
        self.assertEqual(ops.latest([mv, older], "MCK", "2026-12-17")[1], [older])

    def test_ties_count_unique_works_and_require_both_sides(self):
        def credit(person, work):
            return dict(artist=person, target=work, name=person, work=work)
        rows = [credit("A", "one"), credit("B", "one"), credit("B", "one"),
                credit("C", "one"), credit("B", "unrelated")]
        text, evidence = ops.most_shared(rows, dict(id="A", name="A"))
        self.assertIn("đồng hạng", text)
        self.assertEqual({r["artist"] for r in evidence}, {"A", "B", "C"})
        self.assertNotIn("unrelated", text)

    def test_connection_needs_two_supported_credits(self):
        people = [dict(id=name, name=name) for name in ("A", "B")]
        row = dict(role="PERFORMED", target="song", work="Song")
        with patch.object(ops, "credits", side_effect=[[row], []]):
            self.assertEqual(ops.connection(None, people, ops.ACTIVITY, "", "", 3)[1], [])

    def test_filtered_activity_never_extends_the_window(self):
        with patch.object(ops, "credits", return_value=[]) as credits:
            _, evidence = ops.activity(None, {"id": "A", "name": "MCK"}, {"PERFORMED"},
                                       "2026-11-18", "2026-12-17", True, True)
        self.assertEqual(evidence, [])
        credits.assert_called_once()
