"""Notes index behind `ccc recall` / `ccc decisions`, on temporary data only."""
import json
import os

import pytest

from ccc_server import notes_fts as nf


@pytest.fixture
def notes_env(tmp_path, monkeypatch):
    monkeypatch.setenv("CCC_NOTES_HOME", str(tmp_path))
    monkeypatch.setenv("CCC_NOTES_FTS_DB", str(tmp_path / "notes.sqlite"))
    monkeypatch.setenv("CCC_PROJECTS_ROOT", str(tmp_path / "projects"))
    monkeypatch.setenv("WATCHTOWER_LEARNINGS_DIR", str(tmp_path / "learnings"))
    monkeypatch.setenv("DECISION_DESK_DIR", str(tmp_path / "desk"))
    monkeypatch.setenv("CCC_NOTES_SOURCES", str(tmp_path / "sources.json"))
    monkeypatch.setattr(nf, "_SYNC_MIN_INTERVAL_S", 0)
    return tmp_path


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_finds_a_memory_note_written_in_another_project(notes_env):
    write(notes_env / "projects/-repo-a/memory/refund-window.md",
          "---\nname: refund-window\ndescription: Refund window is 30 days\n"
          "metadata:\n  modified: 2026-03-04T10:00:00Z\n---\nThe widget refund window changed from 14 to 30 days.\n")
    write(notes_env / "projects/-repo-a/memory/MEMORY.md", "- [Refund window](refund-window.md)\n")
    hits = nf.search("how long is the widget refund window")
    assert [h["title"] for h in hits] == ["refund-window"]  # the index file itself is not a note
    assert hits[0]["date"] == "2026-03-04" and hits[0]["kind"] == "memory"
    assert "30 days" in hits[0]["text"]


def test_edited_and_deleted_notes_leave_the_index(notes_env):
    p = write(notes_env / "learnings/WIDGET.md", "## Deploy\nDeploy the widget with the blue script.\n")
    assert "blue" in nf.search("widget deploy script")[0]["text"]
    p.write_text("## Deploy\nDeploy the widget with the green script now.\n")
    hits = nf.search("widget deploy script")
    assert len(hits) == 1 and "green" in hits[0]["text"]
    p.unlink()
    assert nf.search("widget deploy script") == []


def test_unchanged_files_are_not_reread(notes_env, monkeypatch):
    for i in range(30):
        write(notes_env / f"projects/-p{i}/memory/n{i}.md", f"Widget fact number {i}.\n")
    nf.search("widget fact")
    reads = []
    real = nf.file_chunks
    monkeypatch.setattr(nf, "file_chunks", lambda *a: reads.append(a[1]) or real(*a))
    nf.search("widget fact")
    assert reads == []
    write(notes_env / "projects/-p3/memory/n3.md", "Widget fact number three, revised.\n")
    nf.search("widget fact")
    assert len(reads) == 1


def test_logged_decisions_drop_reversed_ones(notes_env):
    rows = [
        {"kind": "decided", "id": "D1", "ts": "2026-01-02T00:00:00Z", "question": "Widget color?", "chose": "red"},
        {"kind": "decided", "id": "D2", "ts": "2026-01-03T00:00:00Z", "question": "Widget color?", "chose": "teal"},
        {"kind": "reversed", "id": "D1", "ts": "2026-01-03T00:00:00Z"},
        {"kind": "asked", "ts": "2026-01-04T00:00:00Z", "question": "Widget color again?", "recommend": "pink"},
    ]
    write(notes_env / "desk/decisions.jsonl", "\n".join(map(json.dumps, rows)))
    hits = nf.search("widget color", kinds=("decision",))
    assert [h["text"].split("\n")[0] for h in hits] == ["Chose: teal Why:"]
    assert hits[0]["date"] == "2026-01-03"


def test_decision_lookup_refreshes_only_the_desk_log(notes_env, monkeypatch):
    write(notes_env / "projects/-repo/memory/widget.md", "The widget color is blue.")
    assert nf.search("widget color")[0]["kind"] == "memory"

    def unavailable_projects():
        pytest.fail("Decision lookup inspected unrelated project notes")

    monkeypatch.setattr(nf, "_projects_dir", unavailable_projects)
    row = {"kind": "decided", "id": "D1", "question": "Widget color?", "chose": "red"}
    log = write(notes_env / "desk/decisions.jsonl", json.dumps(row) + "\n")
    assert "Chose: red" in nf.search("widget color", kinds=("decision",))[0]["text"]
    write(log, json.dumps({**row, "chose": "green"}) + "\n")
    assert "Chose: green" in nf.search("widget color", kinds=("decision",))[0]["text"]
    log.unlink()
    assert nf.search("widget color", kinds=("decision",)) == []


def test_tracker_apps_only_and_extra_globs(notes_env):
    apps = notes_env / ".claude/command-center/apps"
    write(apps / "move/data.json", json.dumps({"plan": [], "checklist": [
        {"title": "Switch reminders", "status": "done", "note": "Reminders moved to the widget app 2026-02-01."}]}))
    write(apps / "leads/data.json", json.dumps({"people": [{"name": "Reminders Person", "note": "widget app lead"}]}))
    write(notes_env / "sources.json", json.dumps({"globs": [str(notes_env / "briefs/*.md")]}))
    write(notes_env / "briefs/acme.md", "# Acme\nAcme wants widget reminders by email.\n")
    kinds = {h["kind"]: h["title"] for h in nf.search("widget reminders")}
    assert kinds == {"tracker": "move › checklist › Switch reminders", "doc": "acme › Acme"}


def test_one_file_cannot_fill_the_results(notes_env):
    write(notes_env / "learnings/BIG.md", "\n".join(f"## Widget {i}\nwidget cache rule {i}" for i in range(20)))
    write(notes_env / "learnings/SMALL.md", "## Other\nThe widget cache is cleared nightly, and that is a rule too.\n")
    paths = [os.path.basename(h["path"]) for h in nf.search("widget cache rule", limit=5)]
    assert paths.count("BIG.md") == 2 and "SMALL.md" in paths


def test_never_raises_without_sources_or_terms(notes_env):
    assert nf.search("anything") == []
    assert nf.search("the of and") == []


def test_index_is_private(notes_env):
    nf.search("anything")
    assert oct((notes_env / "notes.sqlite").stat().st_mode & 0o777) == "0o600"


def test_aliases_find_each_other_and_newer_note_leads(notes_env):
    write(notes_env / "sources.json", json.dumps({"aliases": [["widgetworks", "wdg"]]}))
    for name, day, price in (("old", "2024-01-05", "$10"), ("new", "2026-01-05", "$12")):
        write(notes_env / f"projects/-p/memory/{name}-price.md",
              f"---\nname: {name}-price\nmodified: {day}\n---\nWDG monthly price is {price}.\n")
    hits = nf.search("WidgetWorks monthly price")
    assert ["$12" in hits[0]["text"], "$10" in hits[1]["text"]] == [True, True]


def test_days_written_without_a_year_date_a_note():
    day = "2026-01-10"
    assert nf._latest_date("Kelsey, Dec 15: still theirs.", day) == "2025-12-15"
    assert nf._latest_date("Agreed January 3, moves Jan 28.", day) == "2026-01-03"  # the 28th is a plan
    assert nf._latest_date("Signed March 4, 2025.", day) == "2025-03-04"
    assert nf._latest_date("Decided 12 things at Jan 9:30.", day) == ""


def test_editing_a_tracker_does_not_make_its_old_items_look_new(notes_env):
    write(notes_env / ".claude/command-center/apps/move/data.json", json.dumps({"plan": [], "checklist": [
        {"title": "Reminder texts", "note": "The old system sends the widget reminder texts."}]}))
    assert nf.search("widget reminder texts")[0]["date"] == ""


def tracker(env, *items):
    # Unrelated items: word rarity means nothing in a three-note index.
    items = [*items, *((f"Lobby job {i}", f"Shelf {i} is painted.") for i in range(30))]
    write(env / ".claude/command-center/apps/move/data.json", json.dumps({"plan": [], "checklist": [
        {"title": t, "status": "done", "note": n} for t, n in items]}))


def test_newer_item_in_the_same_tracker_leads_the_one_it_replaced(notes_env):
    tracker(notes_env,
            ("Acme sends widget reminder texts", "2026-01-02 Acme sends the widget reminder texts today."),
            ("Widget reminder texts plan", "2026-01-02 Who sends widget reminder texts is open."),
            ("Widget reminder texts: from Bolt", "2026-01-20 Bolt sends them every day until the switch."))
    hits = nf.search("who sends widget reminder texts")
    assert [h["date"] for h in hits] == ["2026-01-20", "2026-01-02"]
    assert "Bolt" in hits[0]["text"] and "Acme" in hits[1]["text"]


def test_newer_but_loosely_related_item_does_not_take_the_lead(notes_env):
    tracker(notes_env,
            ("Acme sends widget reminder texts", "2026-01-02 Acme sends the widget reminder texts today."),
            ("Paint the lobby", "2026-01-20 Colour picked for the widget shelf."))
    assert "Acme" in nf.search("who sends widget reminder texts")[0]["text"]


def test_day_summary_is_added_and_never_takes_a_notes_place(notes_env):
    (notes_env / "sources.json").write_text(json.dumps(
        {"globs": [str(notes_env / "docs/**/*.md")], "daily": [str(notes_env / "docs/daily/*.md")]}))
    for i in range(3):
        write(notes_env / f"projects/-p{i}/memory/n{i}.md", f"The widget refund window note {i} says 30 days.\n")
    for d in range(1, 30):
        write(notes_env / f"docs/daily/2026-03-{d:02}.md", f"## Decisions\nWidget refund window. Widget refund window, day {d}.\n")
    hits = nf.search("widget refund window", limit=3)
    assert [h["kind"] for h in hits] == ["memory", "memory", "memory", "daily"]
    (notes_env / "sources.json").write_text("{}")
    without = nf.search("widget refund window", limit=3)
    assert without == hits[:3]  # same order and scores as with no summaries at all
    (notes_env / "sources.json").write_text(json.dumps({"daily": [str(notes_env / "docs/daily/*.md")]}))
    assert [h["kind"] for h in nf.search("widget refund window", limit=3, kinds=("memory",))] == ["memory"] * 3
    write(notes_env / "docs/daily/2026-04-01.md", "The gizmo is blue.\n")
    assert [h["kind"] for h in nf.search("gizmo blue")] == ["daily"]


def test_each_index_format_has_its_own_file(notes_env, monkeypatch):
    monkeypatch.delenv("CCC_NOTES_FTS_DB")
    now = nf._get_db_path()
    monkeypatch.setattr(nf, "_SCHEMA_VERSION", "older")
    assert nf._get_db_path() != now and nf._get_db_path().parent == now.parent
