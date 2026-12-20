import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

from app.api import media


class CacheTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        db = patch.object(media, 'DB', Path(root.name) / 'images.db')
        db.start()
        self.addCleanup(db.stop)

    def test_list_does_not_download_and_hit_does_not_fetch(self):
        run = Mock(return_value=[{"id":"PER_1","kind":"Person","name":"Artist",
                                 "official":"https://www.youtube.com/channel/UC"+"a"*22,"seed":None}])
        with patch.object(media, "preview", return_value="https://yt3.ggpht.com/artist"), \
             patch.object(media, "store") as save:
            def save_file(key, slot, item):
                with media.connection() as conn:
                    conn.execute("INSERT INTO photos VALUES(?,?,?,?,?,?,?,?,?,?)",
                                 (key,slot,"hash",*item,"image/jpeg",b"image",0))
                return True
            save.side_effect = save_file
            self.assertEqual(media.catalog(["PER_1"]), {})
            save.assert_not_called()
            first = media.resolve(run,"PER_1")
            self.assertEqual(media.resolve(run,"PER_1"), first)
            self.assertEqual(first[0]["url"],"/api/media/PER_1/0/hash")
            save.assert_called_once()
            run.assert_called_once()

    def test_misses_are_cached(self):
        run = Mock(return_value=[{"id":"PER_2"}])
        with patch.object(media,"candidates",return_value=[]):
            self.assertEqual(media.resolve(run,"PER_2"),[])
            self.assertEqual(media.resolve(run,"PER_2"),[])
            run.assert_called_once()

    def test_reject_external_inputs(self):
        for url in ["https://example.org/avatar", "http://i.ytimg.com/test", "https://i.ytimg.com:8888/foo"]:
            with self.assertRaises(ValueError):
                media.fetch(url,media.CDNS,1000)

    def test_follows_credit_instead_of_album_owner(self):
        album = "https://open.spotify.com/album/" + "a"*22
        links = '<a href="/artist/' + 'b'*22 + '">Thai VG</a><a href="/artist/' + 'c'*22 + '">Jade Mckenzie</a>'
        profile = '<meta property="og:title" content="Jade Mckenzie"><meta property="og:image" content="https://i.scdn.co/image/ab676161abc">'
        with patch.object(media, "fetch", side_effect=[links.encode(), profile.encode()]):
            self.assertEqual(media.spotify_portrait(album, "Jade McKenzie")[1], "https://open.spotify.com/artist/"+"c"*22)
        with patch.object(media, "fetch", return_value=(links+links.replace('c'*22,'d'*22)).encode()) as fetch:
            self.assertIsNone(media.spotify_portrait(album, "Jade McKenzie"))
            fetch.assert_called_once()

    def test_featured_work_is_not_a_portrait(self):
        row = dict(role="FEATURED_ON", title="Smile In My Face Ft. Jade Mckenzie",
                   url="https://i.ytimg.com/vi/foo/hqdefault.jpg", platform="youtube",
                   source="https://www.youtube.com/watch?v=foo", credit="Thai VG")
        with patch.object(media, "wiki_portrait", return_value=None):
            items = media.candidates(Mock(return_value=[row]),dict(id="test", name="Jade Mckenzie",
                                     kind="Person", official=None, seed=None))
            self.assertEqual(list(items), [])

    def test_press_image_requires_name_and_trusted_source(self):
        article = dict(source="https://kenh14.vn/story", title="Orange ra mắt MV",
                       image="https://kenh14cdn.com/cover.jpg", credit="Kênh 14")
        run = Mock(side_effect=[[], [dict(article,title="Other"),dict(article,source="https://example.com"),article]])
        with patch.object(media, "wiki_portrait", return_value=None):
            items = list(media.candidates(run,dict(id="test", name="Orange", kind="Show", official=None, seed=None)))
            self.assertEqual(len(items),1)
            self.assertEqual(items[0][3],"Minh họa từ bài báo")

    def test_old_artwork_only_blocked_for_people(self):
        with media.connection() as db:
            for key in ("PER_1","SON_1"):
                db.execute("INSERT INTO photos VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (key,0,"abc","https://i.ytimg.com/vi/test","https://www.youtube.com/watch?v=test",
                            "Label","Minh họa từ nguồn liên quan","image/jpeg",b"old",0))
        self.assertEqual(list(media.catalog(["PER_1","SON_1"])),["SON_1"])

    def test_replacement_uses_free_slot_and_preserves_old_record(self):
        with media.connection() as db:
            db.execute("INSERT INTO photos VALUES(?,?,?,?,?,?,?,?,?,?)",
                       ("PER_1",0,"old","art","url","credit","Minh họa tác phẩm chung","image/jpeg",b"old",0))
        with patch.object(media,"candidates",return_value=[("new","profile","artist","photo")]), patch.object(media,"store") as save:
            media.resolve(Mock(return_value=[{}]),"PER_1")
            self.assertEqual(save.call_args.args[1],1)

    def test_blank_artist_avatar_is_rejected(self):
        self.assertFalse(media.single_face(media.Image.new("RGB", (300,300))))

    def test_approved_portrait_does_not_allow_changed_content(self):
        image = media.io.BytesIO()
        media.Image.new("RGB",(256,256)).save(image,format="JPEG")
        entry = media.portrait_review()["portraits"]["PER_2550"][0]
        item = (entry["url"],entry["source"],entry["credit"],entry["license"])
        with patch.object(media,"single_face",return_value=True):
            self.assertFalse(media.store_bytes("PER_2550",0,item,image.getvalue()))

    def test_unrelated_article_is_not_used_for_person(self):
        run = Mock(return_value=[])
        self.assertEqual(list(media.candidates(run,dict(id="PER_999999",name="Test Artist",
            kind="Person",seed=None,official=None))),[])
        run.assert_called_once()
