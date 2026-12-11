"""Dashboard management screens (Sources / Browse / Plex / Links) and the
source-membership backend they use. Fixture = the Redmi's real rclone layout
(2026-12-11): DhakaFlixAll is a union of 5 servers, one of them a combine."""
import os

import pytest

from app import remotes, tui, tui_views

PHONE = [
    {"name": "DhakaFlix", "type": "http", "url": "http://172.16.50.14/DHAKA-FLIX-14/"},
    {"name": "DhakaFlix7", "type": "http", "url": "http://172.16.50.7/DHAKA-FLIX-7/"},
    {"name": "DhakaFlix12", "type": "http", "url": "http://172.16.50.12/DHAKA-FLIX-12/"},
    {"name": "BDFlix", "type": "http", "url": "http://103.203.93.3/"},
    {"name": "BDFlix4", "type": "http", "url": "http://103.203.93.4/"},
    {"name": "BDFlixNested", "type": "combine", "upstreams": "BDFlix=BDFlix: BDFlix4=BDFlix4:"},
    {"name": "TVA-L", "type": "alias", "remote": "DhakaFlix12:TV-WEB-Series/TV Series A-L"},
    {"name": "TvShows", "type": "union", "upstreams": "TVA-L:"},
    {"name": "DhakaFlixAll", "type": "union",
     "upstreams": "DhakaFlix: DhakaFlix12: BDFlixNested: DhakaFlix7: DhakaFlix10:"},
    {"name": "DhakaFlix9", "type": "http", "url": "http://172.16.50.9/DHAKA-FLIX-9/"},
    {"name": "DhakaFlix10", "type": "http", "url": "http://172.16.50.10/DHAKA-FLIX-10/"},
]


@pytest.fixture
def phone(monkeypatch):
    import app.rclone as rc
    info = [dict(r) for r in PHONE]
    monkeypatch.setattr(rc, "remote_info", lambda: info)
    monkeypatch.setattr(remotes, "SELFTEST", False)
    calls = []

    def update(name, pairs):
        calls.append((name, pairs))
        for r in info:
            if r["name"] == name:
                r.update(pairs)
        return True, ""
    monkeypatch.setattr(remotes, "_config_update", update)
    return info, calls


def test_upstreams_round_trip():
    toks = remotes.split_upstreams('a: "b:My Films:ro" c:path')
    assert toks == ["a:", "b:My Films:ro", "c:path"]
    assert remotes.split_upstreams(remotes.join_upstreams(toks)) == toks
    assert remotes.token_remote("b:My Films:ro", "union") == "b"
    assert remotes.token_remote("Movies=BDFlix4:sub", "combine") == "BDFlix4"


def test_source_tree_matches_the_phone(phone):
    t = remotes.source_tree("DhakaFlixAll:")
    names = [(r["name"], r["depth"]) for r in t["rows"]]
    assert names == [("DhakaFlix", 0), ("DhakaFlix12", 0), ("BDFlixNested", 0), ("BDFlix", 1),
                     ("BDFlix4", 1), ("DhakaFlix7", 0), ("DhakaFlix10", 0)]
    assert [r["name"] for r in t["others"]] == ["DhakaFlix9"]     # not alias/union, not members
    assert t["rows"][3]["parent"] == "BDFlixNested"


def test_include_exclude_edits_only_upstreams(phone):
    info, calls = phone
    r = remotes.set_member("DhakaFlixAll", "DhakaFlix9", True)
    assert r["ok"] and r["remount"]
    assert calls[-1] == ("DhakaFlixAll", {"upstreams": "DhakaFlix: DhakaFlix12: BDFlixNested: DhakaFlix7: "
                                                       "DhakaFlix10: DhakaFlix9:"})
    assert remotes.set_member("DhakaFlixAll", "DhakaFlix9", True)["msg"].endswith("already in DhakaFlixAll")
    remotes.set_member("BDFlixNested", "BDFlix4", False)
    assert calls[-1] == ("BDFlixNested", {"upstreams": "BDFlix=BDFlix:"})
    assert not remotes.set_member("BDFlixNested", "BDFlix", False)["ok"]   # never empty a group
    remotes.set_member("BDFlixNested", "DhakaFlix9", True)
    assert calls[-1][1]["upstreams"].endswith("DhakaFlix9=DhakaFlix9:")    # combine syntax
    assert not remotes.set_member("DhakaFlix7", "DhakaFlix9", True)["ok"]  # not a group


def test_remove_server_guards(phone, monkeypatch, tmp_path):
    from app import links
    monkeypatch.setattr(links, "LINKS_FILE", tmp_path / "none.json")
    r = remotes.remove_server("DhakaFlix12")
    assert not r["ok"] and "alias TVA-L" in r["msg"]          # still used by an alias
    assert "link main" in " ".join(remotes.references("DhakaFlixAll"))
    ran = []

    class P:
        returncode, stderr, stdout = 0, "", ""
    monkeypatch.setattr(remotes.subprocess, "run", lambda a, **k: (ran.append(a), P())[1])
    r = remotes.remove_server("DhakaFlix7")
    assert r["ok"] and r["remount"]
    assert ran[-1][-3:] == ["config", "delete", "DhakaFlix7"]
    assert "DhakaFlix7" not in phone[0][8]["upstreams"]       # taken out of the union first


# ── widgets ──
def test_form_typing_choices_and_validation():
    got = {}

    def submit(v):
        if not v["name"]:
            return "Give it a name"
        got.update(v)
    f = tui_views.Form("T", [{"key": "kind", "label": "Type", "kind": "choice", "choices": ["http", "ftp"]},
                             {"key": "name", "label": "Name"},
                             {"key": "user", "label": "User", "when": lambda v: v["kind"] == "ftp"}], submit)
    assert len(f.visible()) == 2
    f.key("RIGHT")
    assert f.values()["kind"] == "ftp" and len(f.visible()) == 3
    f.key("ENTER")
    f.key("ENTER")
    f.key("ENTER")                      # submit with an empty name
    assert f.err == "Give it a name"
    f.key("UP")
    for ch in "Box":
        f.key(ch)
    f.key("BACK")
    f.key("ENTER")
    assert f.key("ENTER") == "done" and got["name"] == "Bo" and got["kind"] == "ftp"
    assert tui_views.Form("T", [{"key": "a", "label": "A"}], submit).key("ESC") == "cancel"


def test_scan_folder_and_browse(tmp_path, monkeypatch):
    from app import links
    (tmp_path / "Films" / "Alpha (2020)").mkdir(parents=True)
    (tmp_path / "Films" / "a.mkv").write_bytes(b"x" * 2048)
    (tmp_path / "Zed").mkdir()
    monkeypatch.setattr(links, "active_target", lambda: str(tmp_path))
    ui = FakeUI()
    b = tui_views.BrowseView()
    b.open(ui)
    b.loader.wait()
    assert [i["name"] for i in b.items()] == ["Films", "Zed"]
    b.key(ui, "ENTER")
    b.loader.wait()
    assert b.rel == ["Films"]
    assert [(i["name"], i["dir"]) for i in b.items()] == [("Alpha (2020)", True), ("a.mkv", False)]
    assert b.items()[1]["size"] == 2048
    b.key(ui, "BACK")
    b.loader.wait()
    assert b.rel == [] and b.cur == 0
    b.open(ui, path=str(tmp_path / "Films"))
    assert b.rel == ["Films"]


def test_browse_refuses_a_jammed_mount(tmp_path, monkeypatch):
    from app import links
    monkeypatch.setattr(links, "active_target", lambda: str(tmp_path))
    ui = FakeUI()
    ui.snapshot = {"health": {"state": "jammed"}}
    b = tui_views.BrowseView()
    b.open(ui)
    assert "stuck" in b.loader.err and not b.loader.loading


class FakeUI:
    def __init__(self):
        self.snapshot, self.msgs, self.modal, self.acts = None, [], None, []

    def say(self, m):
        self.msgs.append(m)

    def act(self, name, fn, then=None):
        self.acts.append(name)
        r = fn()
        if then:
            then(r)
        return True

    def ask(self, f):
        self.modal = f

    def confirm(self, msg, yes, title=""):
        self.modal = tui_views.Confirm(msg, yes, title)

    def goto(self, tab, **kw):
        self.msgs.append(("goto", tab, kw))


def test_sources_keys_toggle_and_confirm(phone):
    ui = FakeUI()
    v = tui_views.SourcesView()
    v.tree.refresh()
    v.tree.wait()
    names = [i["name"] for i in v.items()]
    v.cur = names.index("DhakaFlix9")
    v.key(ui, " ")                                     # not a member -> include right away
    assert ui.acts == ["include DhakaFlix9"] and v.pending
    v.tree.wait()
    v.cur = [i["name"] for i in v.items()].index("DhakaFlix7")
    v.key(ui, "x")                                     # member -> ask first
    assert isinstance(ui.modal, tui_views.Confirm) and ui.acts == ["include DhakaFlix9"]
    assert ui.modal.key("n") == "cancel"
    v.key(ui, "ENTER")
    assert ui.msgs[-1] == ("goto", "browse", {"remote": "DhakaFlix7:"})


# ── whole screen ──
class FakeEngine:
    heal, busy, history = False, False, {}

    def __init__(self, heal=False):
        pass

    def run_action(self, name, fn, done=None):
        r = fn()
        if done:
            done(r if isinstance(r, dict) else {"ok": True, "msg": str(r)})
        return True


@pytest.mark.parametrize("width", [40, 54, 120])
def test_every_tab_fits_the_screen(phone, monkeypatch, width, tmp_path):
    from app import links
    monkeypatch.setattr(tui, "Engine", FakeEngine)
    monkeypatch.setattr(tui, "recent_events", lambda n: ["2026-12-11 17:34:41  Plex online"])
    monkeypatch.setattr(links, "LINKS_FILE", tmp_path / "links.json")
    monkeypatch.setattr(tui_views, "_links_state", lambda: {
        "active": "main", "links": [{"name": "main", "remote": "DhakaFlixAll:", "target": "/srv/media-mount"}],
        "mounted": ["main"], "saved": False, "remotes": ["DhakaFlixAll", "DhakaFlix9"]})
    d = tui.Dashboard(heal=False, interval=1)
    d.views["links"].loader.fn = tui_views._links_state
    for tab in ("1", "2", "4", "5", "6"):
        assert d.key(tab)
        for v in d.views.values():
            for ld in (getattr(v, "tree", None), getattr(v, "loader", None)):
                if ld:
                    ld.wait()
        rows = d.screen(width, 30)
        assert len(rows) <= 30
        for r in rows:
            assert sum(len(t) for t, _ in r) <= max(40, width), (tab, r)
    d.key("2")
    d.views["sources"].tree.wait()
    text = "\n".join("".join(t for t, _ in r) for r in d.screen(width, 40))
    assert "DhakaFlix9" in text and "NOT IN THE MOUNT" in text
    d.key("a")                                        # add-source form opens on top
    assert isinstance(d.modal, tui_views.Form)
    text = "\n".join("".join(t for t, _ in r) for r in d.screen(width, 40))
    assert "ADD SOURCE" in text
    d.key("ESC")
    assert d.modal is None and d.tab == "sources"
    d.key("ESC")
    assert d.tab == "overview"
    assert d.key("q") is False


def test_norm_key():
    km = {258: "DOWN"}
    assert tui.norm_key("\n", km) == "ENTER" and tui.norm_key("\x7f", km) == "BACK"
    assert tui.norm_key("\x1b", km) == "ESC" and tui.norm_key("é", km) == "é"
    assert tui.norm_key(258, km) == "DOWN" and tui.norm_key("\x01", km) is None


def test_links_form_rejects_a_system_folder(monkeypatch, tmp_path):
    ui = FakeUI()
    v = tui_views.LinksView()
    v.loader.data = {"active": "main", "links": [{"name": "main", "remote": "DhakaFlixAll:",
                                                  "target": str(tmp_path / "m")}],
                     "mounted": [], "saved": True, "remotes": ["DhakaFlixAll", "DhakaFlix9"]}
    v.key(ui, "a")
    f = ui.modal
    f.fields[0]["value"] = "nine"
    f.fields[2]["value"] = "/" if os.name != "nt" else "C:\\"
    f.i = 2
    f.key("ENTER")
    assert f.err and not ui.acts


def test_test_all_pressed_while_loading_runs_later(phone, monkeypatch):
    ran = []
    monkeypatch.setattr(remotes, "check_server", lambda n: (ran.append(n), {"ok": True, "ms": 5, "msg": ""})[1])
    ui = FakeUI()
    v = tui_views.SourcesView()
    v.key(ui, "T")                       # list not loaded yet
    assert v.test_all and not ran
    v.tree.refresh()
    v.tree.wait()
    v.rows(ui, 54, 30)                   # first draw after loading starts the tests
    import time
    for _ in range(50):
        if len(ran) == 7:
            break
        time.sleep(0.02)
    assert sorted(ran) == sorted(["DhakaFlix", "DhakaFlix12", "BDFlix", "BDFlix4", "DhakaFlix7",
                                  "DhakaFlix10", "DhakaFlix9"])
    assert not v.test_all


def test_failure_reasons_from_real_phone_errors():
    f = remotes.failure_reason
    assert f('Failed to lsf with 2 errors: last error was: error in ListJSON: error listing "": failed to readDir: '
             'Get "http://103.203.93.4/": net/http: timeout awaiting response headers') == "server not answering"
    assert f('failed to readDir: Get "http://172.16.50.9/DHAKA-FLIX-9/": dial tcp 172.16.50.9:80: i/o timeout') \
        == "unreachable"


def test_server_add_hint_points_into_the_union(phone, monkeypatch):
    from app import cli_manage, links
    monkeypatch.setattr(links, "active_remote", lambda: "DhakaFlixAll:")
    assert cli_manage._next_step("CTGFun", "CTGFun:").startswith("lanflix server include CTGFun")
    monkeypatch.setattr(links, "active_remote", lambda: "DhakaFlix7:")
    assert cli_manage._next_step("CTGFun", "CTGFun:").startswith("lanflix link add CTGFun")
