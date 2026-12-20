import unittest

from app.api.connections import shortest
from app.api.magazine import activity_keys, summarize
from app.api.music_map import graph, periods
from crawler.magazine_roster import ROSTER_QUERY, show_catalog


def finder(edges):
    def expand(nodes):
        for a,b,verified,n in edges:
            for start,end in [(a,b),(b,a)]:
                if start in nodes:
                    yield dict(start=start,end=end,verified=verified,sources=n,relation_id=a+b)
    return expand


class RadarTests(unittest.TestCase):
    def test_program_map_roles_and_scope(self):
        show = show_catalog()[0]
        sid = show["entity_id"]
        artists = ["PER_0004", "PER_0256"]

        def run(query, **params):
            if query == ROSTER_QUERY:
                return [dict(id=k, name=k, verification_status="verified", show_entity_id=sid) for k in artists]
            if "MATCH (n:Entity)" in query:
                return [dict(id=k, name=k, type="Show" if k == sid else "Person", community=1)
                        for k in params["ids"]]
            self.assertIn("FROM_DOCUMENT", query)
            self.assertEqual(set(params["roles"]), {"GUEST_ON", "JUDGE_ON", "COACH_ON"})
            return [dict(source=k, target=sid, relation=k, relation_id=k) for k in params["roles"]] + [
                dict(source=artists[0], target=artists[1], relation=k, relation_id=k) for k in params["links"]
            ] + [dict(source=artists[1], target=artists[0], relation="DISPUTED_WITH", relation_id="REL_026624"),
                 dict(source=artists[0], target="outside", relation="COLLABORATED_WITH", relation_id="other")]

        result = graph(run)
        self.assertEqual(len(result["edges"]), 5)
        self.assertEqual(len(result["nodes"]), 6)
        self.assertTrue(all(n["shows"] == [show["id"]] for n in result["nodes"]))
        self.assertEqual(result["shows"][0]["verified_artist_count"], 2)

    def test_distance_and_ties(self):
        expand = finder([("a","b",True,2),("b","c",True,3),("a","z",False,8),
                         ("z","c",True,7),("c","d",True,3),("d","e",False,1)])
        self.assertEqual([e["relation_id"] for e in shortest("a","e",expand)], ["ab","bc","cd","de"])
        self.assertIsNone(shortest("a","e",expand,3))
        self.assertIsNone(shortest("a","f",expand))
        self.assertEqual(shortest("a","a",expand), [])

    def test_activity_is_not_mentions(self):
        row = dict(artist_id="a",relation="PERFORMED",related_id="song",quote="credit")
        item = dict(url="https://example.org",relations=[row,row,{**row,"relation":"COMPOSED"},
                   {**row,"relation":"COLLABORATED_WITH","show_only":True}])
        self.assertFalse(activity_keys(item)["pairs"])
        metrics, ranking = summarize(dict(items=[item,item],total=2,top_artists=[
            dict(id="a", name="Artist"),dict(id="b",name="Mention")]))
        self.assertEqual(metrics,dict(documents=2,active=1,pairs=0,songs=1))
        self.assertEqual(ranking,[dict(id="a",name="Artist",documents=2)])

    def test_period_scores(self):
        ranks = periods(lambda *a,**kw:[dict(a="a",an="A",b="b",bn="B",w=3,start=2016)],0)
        self.assertEqual(ranks[0]["period"],"2016–2017")
        self.assertEqual([r["score"] for r in ranks[0]["leaders"]],[0.5,0.5])
        self.assertEqual(ranks[1]["leaders"],[])
