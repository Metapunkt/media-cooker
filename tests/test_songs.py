"""Songs: gates, rounds, polish, archive, bar map and DAW sessions, without a GPU or ComfyUI.

    pipeline/.venv/bin/python -m unittest discover -s pipeline/tests
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PIPELINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPELINE))

from media_cooker import api, decisions, gates, score, songs  # noqa: E402
from media_cooker.project import Project, create  # noqa: E402

BMT = Path(os.environ.get("COOKER_BMT_DIR") or (Path(__file__).resolve().parents[2] / "big_mans_trouble"))
C4C = BMT / "final" / "materials" / "C4c"

SCORE = """X:1
M:4/4
L:1/16
Q:1/4=96
V: Vocal clef=treble name="Vocal Melody" snm="Vocal"
V: Ins clef=treble name="Ins Melody" snm="Inst."
K:Em
% intro
V: Vocal
"Em"z16|"C"z8"D"z8|
V: Ins
E,2B,2G2B,2F2B,2G2B,2|C,2G,2E2G,2D,2A,2F2A,2|
% verse
V: Vocal
"Em"z4B2B2A2A2A2AG-|"C"Gz3B2B2"D"A2A2A2AG-|Z2|
V: Ins
E,2B,2G2B,2F2B,2G2B,2|C,2G,2E2G,2D,2A,2F2A,2|
"""


def tone(path, seconds=3.0, freq=220):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"sine=frequency={freq}:duration={seconds}:sample_rate=48000", "-ac", "2", "-sample_fmt", "s16",
                    str(path)], check=True)


class SongFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cooker_song_test_"))
        create(self.tmp / "proj", "song", "Test")
        cfg = self.tmp / "proj" / "project.yaml"
        cfg.write_text(cfg.read_text(encoding="utf-8").replace("url: http://127.0.0.1:8188", "url: http://127.0.0.1:9"), encoding="utf-8", newline="\n")
        self.p = Project(self.tmp / "proj")
        os.environ["COOKER_ACTOR"] = "director"
        api.song(self.p, "new", "demo", "director", title="Demo")
        self.song = songs.get(self.p, "demo")
        (self.song.folder / "song.yaml").write_text(
            'title: Demo\nstyle: "Alternative rock, distorted guitars, gritty male vocal, English, 96 BPM"\n'
            "lyrics: lyrics.txt\nseed: 5\n", encoding="utf-8", newline="\n")
        self.song.lyrics_path.write_text("[Verse]\nline one of the verse goes here and on\n\n[Chorus]\nhook line\n", encoding="utf-8", newline="\n")
        self.song = songs.get(self.p, "demo")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def rel(self, path):
        return self.p.rel(path)

    def approve(self, checkpoint, scope, *files, verdict="approved", by="director"):
        return api.approve(self.p, checkpoint, scope, "words of the director", list(files), verdict, by)

    def brief(self):
        self.approve("M1", "song:demo", self.rel(self.song.folder / "song.yaml"), self.rel(self.song.lyrics_path))

    def fake_take(self, n, name, op="render", source=None, freq=220):
        d = self.song.round_dir(n)
        d.mkdir(parents=True, exist_ok=True)
        flac = d / f"take_{name}.flac"
        tone(flac, freq=freq)
        info = {"take": name, "round": n, "op": op}
        info |= {"source": source, "edits": []} if source else {"score": self.rel(d / "scores" / "score_0.abc"),
                                                                 "index": 0}
        flac.with_suffix(".json").write_text(json.dumps(info), encoding="utf-8", newline="\n")
        return self.rel(flac)

    def scores(self, n=1):
        d = self.song.round_dir(n) / "scores"
        d.mkdir(parents=True, exist_ok=True)
        (d / "score_0.abc").write_text(SCORE, encoding="utf-8", newline="\n")
        return self.rel(d / "score_0.abc")

    def next(self):
        return api.status(self.p)["next"]

    def test_project_kind_song_has_no_film_gates(self):
        s = api.status(self.p)
        self.assertEqual(s["gates"], [])
        self.assertEqual(s["kind"], "song")
        self.assertEqual(s["next"]["checkpoint"], "M1")

    def test_check_warns_about_essays_keys_and_tags(self):
        (self.song.folder / "song.yaml").write_text(
            'style: "A gritty Nigerian blues rock song in the key of E minor. It should feel warm."\n', encoding="utf-8", newline="\n")
        self.song.lyrics_path.write_text("[Rap Verse]\n(rapped)\nhello\n[Verse]\na\n[Verse]\nb\n", encoding="utf-8", newline="\n")
        w = " ".join(songs.check(self.p, songs.get(self.p, "demo"))["warnings"])
        for part in ("sentences", "key", "no tempo", "[Rap Verse]", "merged", "delivery note"):
            self.assertIn(part, w)

    def test_render_needs_brief_then_go_listing_the_score(self):
        sc = self.scores()
        with self.assertRaises(gates.GateError):
            songs.run(self.p, "render", "demo", "director", dry=True, take="A", score=sc)
        self.brief()
        with self.assertRaises(gates.GateError):
            songs.run(self.p, "render", "demo", "director", dry=True, take="A", score=sc)
        self.approve("M2", "song:demo/r01", self.rel(self.song.round_dir(1) / "round.yaml"))
        with self.assertRaises(gates.GateError):
            songs.run(self.p, "render", "demo", "director", dry=True, take="A", score=sc)
        self.approve("M2", "song:demo/r01", self.rel(self.song.round_dir(1) / "round.yaml"), sc)
        self.assertIsNone(songs.run(self.p, "render", "demo", "director", dry=True, take="A", score=sc))
        with self.assertRaises(ValueError):
            songs.run(self.p, "render", "demo", "director", dry=True, take="A")

    def test_changing_the_brief_blocks_until_approved_again(self):
        sc = self.scores()
        self.brief()
        self.approve("M2", "song:demo/r01", self.rel(self.song.round_dir(1) / "round.yaml"), sc)
        with open(self.song.folder / "song.yaml", "a", encoding="utf-8", newline="\n") as f:
            f.write("# a new style\n")
        with self.assertRaisesRegex(gates.GateError, "changed"):
            songs.run(self.p, "render", "demo", "director", dry=True, take="A", score=sc)
        self.brief()
        with self.assertRaisesRegex(gates.GateError, "stale"):
            songs.run(self.p, "render", "demo", "director", dry=True, take="A", score=sc)

    def test_four_takes_then_stop_and_verdicts_before_a_new_round(self):
        sc = self.scores()
        self.brief()
        self.approve("M2", "song:demo/r01", self.rel(self.song.round_dir(1) / "round.yaml"), sc)
        made = [self.fake_take(1, n) for n in "ABCD"]
        with self.assertRaisesRegex(gates.GateError, "4 takes"):
            songs.run(self.p, "render", "demo", "director", dry=True, take="E", score=sc)
        with self.assertRaisesRegex(ValueError, "never overwritten"):
            songs.run(self.p, "render", "demo", "director", dry=True, take="A", score=sc)
        self.assertEqual(self.next()["checkpoint"], "M3")
        with self.assertRaisesRegex(gates.GateError, "M3 verdicts missing"):
            api.song(self.p, "round", "demo", "director", change="tempo +8%")
        for f in made:
            self.approve("M3", "song:demo/r01", f, verdict="rejected")
        with self.assertRaises(ValueError):
            api.song(self.p, "round", "demo", "director")
        api.song(self.p, "round", "demo", "director", change="tempo +8%")
        self.assertEqual(self.song.rounds(), [1, 2])

    def test_two_strikes_refuse_a_third_round(self):
        sc = self.scores()
        self.brief()
        for n in (1, 2):
            if n == 2:
                api.song(self.p, "round", "demo", "director", change="style tags")
            self.approve("M2", f"song:demo/r{n:02d}", self.rel(self.song.round_dir(n) / "round.yaml"), sc)
            self.approve("M3", f"song:demo/r{n:02d}", self.fake_take(n, f"T{n}"), verdict="rejected")
        self.assertIn("diagnosis", self.next()["action"])
        with self.assertRaisesRegex(gates.GateError, "two rounds"):
            api.song(self.p, "round", "demo", "director", change="a third try")

    def test_retake_only_from_a_take_called_close(self):
        sc = self.scores()
        self.brief()
        self.approve("M2", "song:demo/r01", self.rel(self.song.round_dir(1) / "round.yaml"), sc)
        a, b = self.fake_take(1, "A"), self.fake_take(1, "B")
        self.approve("M3", "song:demo/r01", a, verdict="approved")
        self.approve("M3", "song:demo/r01", b, verdict="rejected")
        api.song(self.p, "round", "demo", "director", change="retake A's lost words")
        r2 = self.rel(self.song.round_dir(2) / "round.yaml")
        self.approve("M2", "song:demo/r02", r2, a, b)
        with self.assertRaisesRegex(gates.GateError, "close"):
            songs.run(self.p, "retake", "demo", "director", dry=True, take="B2", source=b, bars=["4-8"])
        self.assertIsNone(songs.run(self.p, "retake", "demo", "director", dry=True, take="A2", source=a,
                                    bars=["4-8", "12-14"]))
        with self.assertRaisesRegex(ValueError, "lo-hi"):
            songs.run(self.p, "retake", "demo", "director", dry=True, take="A2", source=a, bars=["8-4"])

    def test_scopes_are_checked(self):
        with self.assertRaises(gates.GateError):
            self.approve("M2", "song:demo", self.rel(self.song.folder / "song.yaml"))
        with self.assertRaises(gates.GateError):
            self.approve("M1", "song:demo/r01", self.rel(self.song.folder / "song.yaml"))
        with self.assertRaises(gates.GateError):
            api.approve(self.p, "M1", "song:demo", "ok", [], "approved", "director")

    def test_an_agent_records_the_directors_words_not_its_own(self):
        rec = self.approve("M1", "song:demo", self.rel(self.song.folder / "song.yaml"), by="agent:test")
        self.assertEqual(rec["by"], "director (via agent:test)")

    def test_tempo_writes_a_new_score_and_warns_past_ten_percent(self):
        sc = self.scores()
        r = api.song(self.p, "tempo", "demo", "director", score=sc, bpm=110)
        self.assertIn("uncanny", r["note"])
        self.assertIn("Q:1/4=110", (self.p.root / r["made"][0]).read_text(encoding="utf-8"))
        self.assertIn("+15%", r["note"])

    def test_polish_archive_barmap_and_sessions_after_the_pick(self):
        sc = self.scores()
        self.brief()
        self.approve("M2", "song:demo/r01", self.rel(self.song.round_dir(1) / "round.yaml"), sc)
        a = self.fake_take(1, "A")
        self.approve("M3", "song:demo/r01", a)
        with self.assertRaises(gates.GateError):
            api.song(self.p, "lift", "demo", "director", file=a)
        self.approve("M4", "song:demo", a)
        with self.assertRaisesRegex(gates.GateError, "stems"):
            api.song(self.p, "lift", "demo", "director", file=a)
        tone(self.song.round_dir(1) / "take_A_vocals.flac", freq=440)
        lifted = api.song(self.p, "lift", "demo", "director", file=a, db=3)["made"][0]
        self.assertTrue(lifted.endswith("take_A_lift3dB.flac"))
        self.assertLessEqual(songs._peak_db(self.p.root / lifted), -0.9)
        other = self.fake_take(1, "B")
        with self.assertRaisesRegex(gates.GateError, "picked take"):
            api.song(self.p, "lift", "demo", "director", file=other)
        self.approve("M4", "song:demo", lifted)
        self.assertIn("archive", self.next()["action"])
        m = songs.archive(self.p, self.song, "director")
        self.assertEqual(m["stems"], ["instrumental.flac", "vocals.flac"])
        manifest = json.loads((self.song.folder / "final" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["take"], a)
        self.assertEqual([x["file"] for x in manifest["lineage_newest_first"]], [lifted, a])
        self.assertIn(a, manifest["verdicts"])
        self.assertIn("barmap", self.next()["action"])
        bm = api.song(self.p, "barmap", "demo", "director", offset=0.0)
        data = json.loads((self.p.root / bm["made"][0]).read_text(encoding="utf-8"))
        self.assertEqual(data["bar_s"], 2.5)
        self.assertEqual([s["bars"] for s in data["sections"]], [[0, 2], [2, 6]])
        self.assertIn("session", self.next()["action"])

        from media_cooker import daws
        lm = daws.get("lmms")
        r = songs.session(self.p, self.song, "director", daw="lmms", render=True) if lm.binary(self.p) else None
        if r:
            self.assertAlmostEqual(songs._duration(self.p.root / r["made"][2]), 3.0, delta=0.05)
            mmp = (self.p.root / r["made"][1]).read_text(encoding="utf-8")
            self.assertIn('bpm="96"', mmp)
            self.assertIn("vocals.flac", mmp)
            self.assertNotIn("take_B", mmp)
            session = json.loads((self.song.folder / "session" / "session.json").read_text(encoding="utf-8"))
            self.assertEqual(next(t for t in session["tracks"] if t["name"] == "vocals")["gain_db"], 3)
        blender = shutil.which("blender") or os.environ.get("COOKER_BLENDER", "")
        if blender and Path(blender).is_file():
            cfg = self.p.root / "project.yaml"
            cfg.write_text(cfg.read_text(encoding="utf-8").replace('binary: ""', f'binary: "{blender}"', 1), encoding="utf-8", newline="\n")
            self.p = Project(self.p.root)
            r = songs.session(self.p, self.song, "director", daw="blender", render=True)
            self.assertTrue((self.p.root / r["made"][1]).is_file())
            self.assertGreater(songs._duration(self.p.root / r["made"][2]), 2.5)
            self.assertIn("delivered", self.next()["action"])


class Scores(unittest.TestCase):
    def test_sections_and_barmap(self):
        self.assertEqual(score.sections(SCORE), [("intro", 2), ("verse", 4)])
        bm = score.barmap(SCORE, 12.0, 0.5)
        self.assertEqual(bm["bars"][:3], [0.5, 3.0, 5.5])
        self.assertEqual(bm["sections"][1]["name"], "verse 1")

    @unittest.skipUnless((C4C / "project" / "score.abc").is_file(), "Big Man's Trouble archive not on this machine")
    def test_big_mans_trouble_matches_the_hand_made_bar_map(self):
        abc = (C4C / "project" / "score.abc").read_text(encoding="utf-8")
        hand = json.loads((BMT / "video" / "barmap.json").read_text(encoding="utf-8"))
        bm = score.barmap(abc, 176.0, hand["bar0_s"])
        self.assertAlmostEqual(bm["bar_s"], hand["bar_s"], places=3)
        self.assertEqual(bm["bars"][:len(hand["bars"])], hand["bars"])
        self.assertEqual(bm["sections"][0]["bars"], hand["sections"][0]["bars"])
        self.assertEqual(bm["sections"][1]["bars"], hand["sections"][1]["bars"])


class SongKey(unittest.TestCase):
    @unittest.skipUnless((C4C / "take.flac").is_file(), "Big Man's Trouble archive not on this machine")
    def test_key_matches_yue2s_own(self):
        from media_cooker.adapters.yue2 import song_key
        want = json.loads((C4C / "manifest.json").read_text(encoding="utf-8"))["yue2_song_key"]
        self.assertEqual(song_key(C4C / "take.flac"), want)


class FilmUnchanged(unittest.TestCase):
    def test_film_route_and_checkpoints(self):
        from media_cooker.harness import SKILL, route
        self.assertEqual(route(), SKILL.read_text(encoding="utf-8").strip())
        self.assertEqual(gates.UNIT_ORDER, ("C4", "C5", "C6", "C7"))
        for c in ("C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8"):
            self.assertIn(c, gates.CHECKPOINTS)
        gates.check_scope("C5", "shot:1.02")
        gates.check_scope("C3", "cast:lola")

    def test_decisions_are_append_only_records(self):
        self.assertEqual(decisions.VERDICTS, ("approved", "rejected", "note"))


if __name__ == "__main__":
    unittest.main()
