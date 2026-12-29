"""Coding sessions listed under each client (CCC-990). Synthetic data only."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ccc_server import client_conversations as cc
from ccc_server import client_sessions as cs
from tests.test_client_conversations import T0, write_eve

CHAT = "11111111-2222-3333-4444-555555555555"
CHAT_2 = "22222222-2222-3333-4444-555555555555"


def ident(name="Work", mtime=T0, **extra):
    return {"name": name, "engine": "claude", "repo_path": "", "mtime": mtime, "spawned_via": "",
            "archived": False, "trashed": False, "has_conversation_row": True, **extra}


class ClientSessionsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.repo = "/srv/work/example-site"
        self.queues = {"SITE-TEST": {"repo_path": self.repo}}
        self.db = self.dir / "queues.db"
        con = sqlite3.connect(self.db)
        con.execute("create table items (project text, ref text, updated_at text, rev integer, item_json text)")
        con.commit()
        con.close()
        self.cfg = {"sources": [], "watchtower_db": str(self.db)}
        self.add_client("one", CHAT, "example-bakery", "SITE-TEST-1")
        patch = mock.patch.object(cc, "_state_dir", lambda: self.dir)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(cc.reset_for_tests)
        self.addCleanup(cs.reset_for_tests)
        cc.reset_for_tests()
        cs.reset_for_tests()

    def add_client(self, folder, sid, tenant, ref):
        d = self.dir / folder
        d.mkdir()
        sessions, requests = write_eve(d, sid=sid, run="wrun_" + folder)
        for path, old, new in ((sessions / f"{sid}.jsonl", "example-bakery", tenant),
                               (requests, "SITE-TEST-1", ref)):
            path.write_text(path.read_text().replace(old, new))
        self.cfg["sources"].append({"type": "eve", "sessions_dir": str(sessions), "requests": str(requests)})
        self.save()

    def save(self):
        (self.dir / cc.CONFIG_NAME).write_text(json.dumps(self.cfg))

    def ticket(self, ref, claims=(), current=None, title="Holiday hours", rev=2 ** 62):
        item = {"title": title, "claimed_session_id": current,
                "history": [{"event": "claim", "by": {"session_id": s}} for s in claims]}
        con = sqlite3.connect(self.db)
        con.execute("insert into items values (?,?,?,?,?)",
                    (ref.rsplit("-", 1)[0], ref, ref, rev, json.dumps(item)))
        con.commit()
        con.close()

    def rows(self, identities, client="example-bakery"):
        entry = cs.payload(identities, self.queues)["clients"].get(client)
        return [r["session_id"] for r in entry["sessions"]] if entry else []

    def test_links_by_ticket_and_by_repo_newest_first(self):
        # Several near-maximal revisions: summing them must not overflow.
        self.ticket("SITE-TEST-1", claims=["old"], current="now")
        self.ticket("SITE-TEST-2", claims=["old"])
        self.ticket("SITE-TEST-3")
        ids = {"old": ident(mtime=T0), "now": ident(mtime=T0 + 30),
               "repo": ident(mtime=T0 + 20, repo_path=self.repo + "/web"),
               "sibling": ident(repo_path=self.repo + "-other"),
               "elsewhere": ident(repo_path="/srv/work/unrelated")}
        self.assertEqual(self.rows(ids), ["now", "repo", "old"])
        self.assertEqual(cs.payload(ids, self.queues)["chats"], {CHAT: "example-bakery"})

    def test_worker_shows_its_ticket_and_idle_worker_is_dropped(self):
        self.ticket("SITE-TEST-1", claims=["w"])
        ids = {"w": ident("Drain the SITE-TEST WatchTower queue"),
               "idle": ident("Drain the SITE-TEST WatchTower queue", repo_path=self.repo)}
        rows = cs.payload(ids, self.queues)["clients"]["example-bakery"]["sessions"]
        self.assertEqual([(r["session_id"], r["title"], r["ref"]) for r in rows],
                         [("w", "Holiday hours", "SITE-TEST-1")])

    def test_helpers_trash_and_the_chat_itself_are_left_out(self):
        self.ticket("SITE-TEST-1", claims=["binned", "unknown", CHAT])
        ids = {"binned": ident(trashed=True), CHAT: ident(repo_path=self.repo),
               "helper": ident(repo_path=self.repo, spawned_via="subagent"),
               "run": ident(repo_path=self.repo, spawned_via="ccc-run"),
               "rowless": ident(repo_path=self.repo, has_conversation_row=False)}
        self.assertEqual(self.rows(ids), [])

    def test_shared_queue_belongs_to_no_client(self):
        self.add_client("two", CHAT_2, "example-florist", "SITE-TEST-2")
        self.ticket("SITE-TEST-1", claims=["a"])
        ids = {"a": ident(), "b": ident(repo_path=self.repo)}
        self.assertEqual(cs.payload(ids, self.queues)["clients"], {})

    def test_shared_folder_belongs_to_no_client_but_tickets_still_count(self):
        self.add_client("two", CHAT_2, "example-florist", "FLOWER-1")
        self.queues["FLOWER"] = {"repo_path": self.repo}
        self.ticket("FLOWER-1", claims=["f"])
        ids = {"f": ident(), "b": ident(repo_path=self.repo)}
        self.assertEqual(self.rows(ids), [])
        self.assertEqual(self.rows(ids, "example-florist"), ["f"])

    def test_extra_session_folder(self):
        self.cfg["session_folders"] = {"SITE-TEST": ["/srv/work/example-flyers"]}
        self.save()
        self.assertEqual(self.rows({"x": ident(repo_path="/srv/work/example-flyers")}), ["x"])

    def test_list_is_capped_and_reports_the_total(self):
        ids = {f"s{i}": ident(mtime=T0 + i, repo_path=self.repo) for i in range(cs.MAX_SESSIONS + 5)}
        entry = cs.payload(ids, self.queues)["clients"]["example-bakery"]
        self.assertEqual((entry["total"], len(entry["sessions"])), (cs.MAX_SESSIONS + 5, cs.MAX_SESSIONS))
        self.assertEqual(entry["sessions"][0]["session_id"], f"s{cs.MAX_SESSIONS + 4}")

    def test_chat_lookup_is_complete_scoped_and_reuses_sidebar_build(self):
        self.add_client("two", CHAT_2, "example-florist", "FLOWER-1")
        self.ticket("FLOWER-1", claims=["other"])
        ids = {f"s{i}": ident(mtime=T0 + i, repo_path=self.repo, archived=i == 0)
               for i in range(cs.MAX_SESSIONS + 5)}
        ids["other"] = ident()
        result = cs.payload(ids, self.queues, chat=CHAT)
        self.assertEqual(result["client"], "example-bakery")
        self.assertEqual(result["total"], cs.MAX_SESSIONS + 5)
        self.assertEqual([r["session_id"] for r in result["sessions"]],
                         [f"s{i}" for i in reversed(range(cs.MAX_SESSIONS + 5))])
        self.assertTrue(result["sessions"][-1]["archived"])
        self.assertEqual(cs.payload(ids, self.queues, chat="unknown")["sessions"], [])
        self.assertEqual(cs.payload(ids, self.queues, chat=CHAT_2)["total"], 1)
        self.assertEqual(len(self.rows(ids)), cs.MAX_SESSIONS)
        self.assertEqual(cs.COUNTERS["build"], 1)

    def test_no_sources_or_no_watchtower_is_empty_not_an_error(self):
        self.db.unlink()
        self.assertEqual(self.rows({"a": ident()}), [])
        self.cfg = {}
        self.save()
        self.assertEqual(cs.payload({"a": ident()}, {}), {"chats": {}, "clients": {}})

    def test_repeat_calls_do_no_ticket_reads_or_builds(self):
        self.ticket("SITE-TEST-1", claims=["a"])
        ids = {f"s{i}": ident(repo_path=self.repo) for i in range(2000)}
        ids["a"] = ident()
        for _ in range(5):
            cs.payload(ids, self.queues)
        self.assertEqual(cs.COUNTERS, {"tickets": 1, "build": 1})
        cs.payload(dict(ids), self.queues)  # sessions changed: tickets stay cached
        self.assertEqual(cs.COUNTERS, {"tickets": 1, "build": 2})
        self.ticket("SITE-TEST-2", claims=["s1"])
        cs.payload(ids, self.queues)
        self.assertEqual(cs.COUNTERS, {"tickets": 2, "build": 3})


if __name__ == "__main__":
    unittest.main()
