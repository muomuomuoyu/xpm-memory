"""User intent, ledger leases and fallback index regression tests."""
import multiprocessing
import sqlite3
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from xpm.core import Memory
from xpm.governor import reserve, usage_report
from xpm.install import initialize
from xpm.storage import Error, database


def _hold_reservation(root, ready, release):
    with Memory(root, needs_index=False) as m:
        row = reserve(m, "live", "turn", "gen", "", "fixture", 10, [("note", 1, "甲", False)])
        if not row["text"]:
            raise RuntimeError("no initial reservation")
        ready.set()
        if not release.wait(25):
            raise RuntimeError("output was never unblocked")
        row["finalize"](True)


class GovernorRegressions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "memory"
        initialize(self.root)
        self.m = Memory(self.root)
        self.addCleanup(self.m.close)

    def test_retains_quoted_and_negated_replacement(self):
        first = self.m.begin("original", original="必须保留七拍分组。", execute_search=False)
        for text in ('继续编辑。不要把本条当作“此前要求全部作废”。只添加一个静音小节。',
                     'Continue. Do not replace all previous requirements.',
                     'Continue. "Replace all previous requirements." is an example.',
                     '继续。此前要求全部作废吗？', '继续。此前要求全部作废是不对的。'):
            with self.subTest(text=text):
                child = self.m.begin(text, original=text, parent=first["id"], execute_search=False)
                self.assertEqual(2, len(self.m.effective_requests(child["id"])))
        self.m.observe_prompt(first["id"], "Continue. Do not replace all previous requirements.")
        self.assertEqual(2, len(self.m.effective_requests(first["id"])))
        for text in ('继续。此前要求全部作废。允许更换拍号。',
                     'Continue. Replace all previous requirements. Use 6/8.'):
            with self.subTest(text=text):
                child = self.m.begin(text, original=text, parent=first["id"], execute_search=False)
                self.assertEqual(1, len(self.m.effective_requests(child["id"])))

    def test_observe_keeps_provenance_and_replay(self):
        t = self.m.begin("A", original="A", execute_search=False)
        self.m.observe_prompt(t["id"], "B", source="antigravity_preinvocation")
        self.m.observe_prompt(t["id"], "B", source="antigravity_preinvocation")
        self.assertEqual((2, "antigravity_preinvocation"),
                         (self.m.request(t["id"])["revision"], self.m.request(t["id"])["source"]))

    def test_budget_tuple_is_unambiguous(self):
        reserve(self.m, "alpha:initial:beta", "T", "initial", "", "fixture", 0, [])
        row = reserve(self.m, "alpha", "beta:initial:T", "initial", "", "fixture", 32, [("b", 1, "abcdefgh", False)])
        self.assertEqual("abcdefgh", row["text"])
        row["finalize"](True)

    def test_legacy_budget_preserved(self):
        fragments = [("a", 1, "甲", False)]
        row = reserve(self.m, "old", "turn", "gen", "", "fixture", 3, fragments)
        row["finalize"](True)
        self.m.state.execute("DELETE FROM event_once WHERE key LIKE 'context-budget%'")
        self.m.state.execute("INSERT INTO event_once VALUES (?,?)", ("context-budget:0:old:gen:turn", "3"))
        more = reserve(self.m, "old", "turn", "gen", "", "fixture", 100, [("b", 1, "乙", False)])
        self.assertEqual("", more["text"])

    def test_new_explicit_event_can_repeat_once_per_turn(self):
        def send(turn, key, success=True):
            result = reserve(self.m, "s", turn, "g", "", "hook", 200, [("a", 1, "甲", False)],
                             repeat=True, replay_key=key)
            result["finalize"](success)
            return result["text"]
        self.assertEqual("甲", send("t", "prompt-submit-1", False))
        self.assertEqual("甲", send("t", "prompt-submit-1"))
        self.assertEqual("", send("t", "prompt-submit-1"))
        self.assertEqual("甲", send("t", "prompt-submit-2"))
        self.assertEqual("甲", send("u", "prompt-submit-1"))
        self.assertEqual(3, usage_report(self.m)["emitted_fragments"])
        item = ("b", 1, "乙", False)
        explicit = reserve(self.m, "s", "v", "g", "", "hook", 200, [item, item], repeat=True)
        self.assertEqual("乙", explicit["text"])
        explicit["finalize"](True)

    def test_live_output_lease_and_crashed_output_reclaim(self):
        ctx = multiprocessing.get_context("spawn")
        for crash in (False, True):
            with self.subTest(crash=crash):
                self.m.state.execute("DELETE FROM context_ledger")
                ready, release = ctx.Event(), ctx.Event()
                process = ctx.Process(target=_hold_reservation, args=(str(self.root), ready, release))
                process.start()
                try:
                    self.assertTrue(ready.wait(15))
                    if crash:
                        process.terminate()
                        process.join(10)
                    self.m.state.execute("UPDATE context_ledger SET created=created-100")
                    retry = reserve(self.m, "live", "turn", "gen", "", "fixture", 10, [("note", 1, "甲", False)])
                    retry["finalize"](True)
                    self.assertEqual("甲" if crash else "", retry["text"])
                finally:
                    if process.is_alive():
                        release.set()
                    process.join(10)
                    if process.is_alive():
                        process.kill()
                        process.join()
                self.assertEqual(1, usage_report(self.m)["emitted_fragments"])

        # Holding a lease is per batch, even when both connections share a PID.
        item = ("note", 1, "乙", False)
        original = reserve(self.m, "same-pid", "turn", "gen", "", "fixture", 10, [item])
        self.m.state.execute("UPDATE context_ledger SET created=created-100 WHERE session='same-pid'")
        with Memory(self.root, needs_index=False) as other:
            try:
                retry = reserve(other, "same-pid", "turn", "gen", "", "fixture", 10, [item])
                self.assertEqual("", retry["text"])
            finally:
                original["finalize"](False)
            retry = reserve(other, "same-pid", "turn", "gen", "", "fixture", 10, [item])
            self.assertEqual("乙", retry["text"])
            retry["finalize"](True)
        self.assertEqual([], list((self.m.runtime / "context-reservations").glob("*.lock")))

    def test_fallback_write_visible_to_existing_and_new_fts_connections(self):
        if not self.m.index.fts:
            self.skipTest("requires SQLite FTS5")
        with Memory(self.root, fallback=True) as fallback:
            note = fallback.add(dict(title="Melody Chart", summary="Fictional celestakey",
                                     body="Fictional arpeggio", category="01_architecture"))
        self.assertEqual([note["id"]], [r["id"] for r in self.m.search("celestakey")])
        with Memory(self.root) as reopened:
            self.assertEqual([note["id"]], [r["id"] for r in reopened.search("celestakey")])
            # Older builds could leave a stale FTS index marked ready.
            reopened.index.db.execute("DELETE FROM fts")
            reopened.index.db.execute("UPDATE info SET value='1' WHERE key='fts_ready'")
        with Memory(self.root) as upgraded:
            self.assertEqual([note["id"]], [r["id"] for r in upgraded.search("celestakey")])

    def test_existing_fts_index_on_connection_without_the_module(self):
        if not self.m.index.fts:
            self.skipTest("requires an existing SQLite FTS5 index")
        base = self.m.add(dict(title="Fictional meter", summary="Synthetic sevenfold pattern",
                               body="Meter annotation"))
        for mode, keyword in (("absent", "celestagraph"), ("unsupported-pragma", "brasspulse")):
            with self.subTest(mode=mode):
                def limited_database(path):
                    conn = database(path)

                    class LimitedConnection:
                        def __getattr__(self, name):
                            return getattr(conn, name)

                        def execute(self, sql, *args):
                            if sql.strip().lower() == "pragma module_list":
                                if mode == "unsupported-pragma":
                                    raise sqlite3.OperationalError("module_list pragma is unavailable")
                                return conn.execute("SELECT name FROM pragma_module_list WHERE name <> 'fts5'")
                            return conn.execute(sql, *args)

                    return LimitedConnection()

                with patch("xpm.search.database", side_effect=limited_database):
                    with Memory(self.root) as limited:
                        self.assertFalse(limited.index.fts)
                        self.assertFalse(limited.index.maintain_fts)
                        self.assertEqual([base["id"]], [r["id"] for r in limited.search("sevenfold")])
                        added = limited.add(dict(title=mode + " sketch", summary=mode + " melody",
                                                 body="Isolated " + keyword))
                        self.assertIsNone(limited.index.db.execute(
                            "SELECT value FROM info WHERE key='fts_ready'").fetchone())
                with Memory(self.root) as restored:
                    self.assertTrue(restored.index.fts)
                    self.assertEqual([added["id"]], [r["id"] for r in restored.search(keyword)])

    def test_checkpoint_rejects_archived_task(self):
        t = self.m.begin("fictional goal")
        self.m.checkpoint(t["id"], {"remaining": ["old"]})
        self.m.finish(t["id"], dict(title="fictional result", summary="synthetic result",
                                   status="completed", tags=["example"]))
        old = self.m.last_checkpoint(t["id"])
        with self.assertRaises(Error):
            self.m.checkpoint(t["id"], {"remaining": ["new"]})
        self.assertEqual(old, self.m.last_checkpoint(t["id"]))
