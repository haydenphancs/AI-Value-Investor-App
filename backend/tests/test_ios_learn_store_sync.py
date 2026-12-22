"""Merge rules of the iOS Learn stores: one account on two phones, offline taps, quick taps.

WHY. Each removable store treated "this phone has it, the server does not" as "this phone has an
offline add to push". With a second phone on the account that reads a removal (or a newer bookmark)
made THERE as work to undo: launching the stale phone re-POSTed the old value and, for the book
bookmark, DELETEd the new one. The cure is an explicit, persisted set of unconfirmed local adds.

There is no XCTest target, so this file has two halves:
  1. a small Python model of each store, driven through the two-phone sequences;
  2. source scans pinning the Swift lines the model mirrors (comment-stripped, brace-bounded,
     mutation-checked by hand). If a scan fails, change the model together with the Swift.
"""

import random
import re
from pathlib import Path

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_BOOKMARKS = _IOS / "Services/BookmarkStore.swift"
_MOVES = _IOS / "Services/MoneyMovesProgressStore.swift"
_MOVE_BOOKMARK = _IOS / "Services/MoneyMoveBookmarkStore.swift"
_BOOKS = _IOS / "Services/BookProgressStore.swift"
_JOURNEY = _IOS / "Services/JourneyProgressStore.swift"
_JOURNEY_VM = _IOS / "ViewModels/InvestorPathViewModel.swift"


# ══ 1. The model ═══════════════════════════════════════════════════════════════


class ListServer:
    """GET/POST/DELETE of /learn/bookmarks and /learn/progress/money_move. Most-recent-first."""

    def __init__(self, *rows):
        self.rows = list(rows)
        self.swallow_inserts = False   # a failed insert answered 200 (the backend did, until 2026-12)

    def get(self):
        return list(self.rows)

    def add(self, key, refresh=False):
        """`refresh`: the book-bookmark POST re-stamps an existing row (2026-12-21), so a
        re-tapped title moves to the head; a Money Moves completion keeps its first time."""
        if self.swallow_inserts:
            return self.get()
        if key not in self.rows:
            self.rows.insert(0, key)
        elif refresh:
            self.rows.remove(key)
            self.rows.insert(0, key)
        return self.get()

    def remove(self, key):
        self.rows = [r for r in self.rows if r != key]
        return self.get()


class SlotServer:
    """PUT (replaces) / DELETE (by name) / GET of /learn/money-move-bookmark."""

    def __init__(self, value=None):
        self.value = value

    def get(self):
        return self.value

    def put(self, slug):
        self.value = slug
        return self.value

    def remove(self, slug):
        if self.value == slug:
            self.value = None
        return self.value


class _Phone:
    """What the three stores share: the version token, the serial queue, one GET at a time."""

    def __init__(self, server, online=True):
        self.server, self.online = server, online
        self.version = 0
        self.queue = []          # writes waiting their turn, in tap order
        self.sent = None         # the write on the wire: (write, token, response)
        self.got = None          # the GET on the wire: (token, response)

    # one write, in two halves, so a test can act between them
    def send_next(self):
        assert self.sent is None, "the queue is serial"
        write = self.queue.pop(0)
        if not self.still_wanted(write):
            return False
        token = self.version
        self.before_send(write)
        self.sent = (write, token, self.transmit(write) if self.online else None)
        return True

    def land(self):
        write, token, response = self.sent
        self.sent = None
        if response is not None:
            self.on_response(write, token, response)

    def lose_response(self):
        """The server applied it; the phone saw a timeout."""
        self.sent = None

    def drain(self):
        while self.queue or self.sent:
            if self.sent or self.send_next():
                self.land()

    def start_get(self):
        self.got = (self.version, self.server.get()) if self.online else None

    def finish_get(self):
        got, self.got = self.got, None
        if got is not None and got[0] == self.version:
            self.on_get(got[1])

    def hydrate(self):
        self.start_get()
        self.finish_get()
        self.drain()

    def before_send(self, write):
        pass

    def in_flight(self, key):
        writes = self.queue + ([self.sent[0]] if self.sent else [])
        return any(w[1] == key for w in writes)


class _KeyedPhone(_Phone):
    """BookmarkStore / MoneyMovesProgressStore: pending adds, tombstones, confirm-by-listing."""

    def __init__(self, server, local=(), online=True, legacy=False, tombstones=()):
        super().__init__(server, online)
        self.local = list(local)
        self.pending = set()
        self.tombstones = set(tombstones)
        self.needs_seed = legacy and bool(self.local)

    def still_wanted(self, write):
        kind, key = write
        return key in (self.pending if kind == "add" else self.tombstones)

    REFRESH_ON_READD = False

    def transmit(self, write):
        kind, key = write
        if kind == "add":
            return self.server.add(key, refresh=self.REFRESH_ON_READD)
        return self.server.remove(key)

    def on_response(self, write, token, response):
        kind, key = write
        if token == self.version:
            self.merge_response(response)
        if kind == "add":
            if key in response and key in self.pending:
                self.pending.discard(key)
                self.version += 1
        elif key in self.tombstones:
            self.tombstones.discard(key)
            self.version += 1

    def on_get(self, remote):
        if self.needs_seed:
            self.needs_seed = False
            self.seed(remote)
        self.adopt(remote)
        self.tombstones -= {
            k for k in self.tombstones if k not in remote and not self.in_flight(k)
        }
        self.pending -= {k for k in self.pending if k in remote and not self.in_flight(k)}
        self.queue += [("add", k) for k in sorted(self.pending) if k not in remote]
        self.queue += [("remove", k) for k in sorted(self.tombstones) if k in remote]


class BookPhone(_KeyedPhone):
    REFRESH_ON_READD = True   # POST /learn/bookmarks re-stamps an existing row

    def tap(self, title):
        self.needs_seed = False
        if title in self.local:
            self.local.remove(title)
            self.pending.discard(title)
            self.tombstones.add(title)
            self.queue.append(("remove", title))
        else:
            displaced = [t for t in self.local if t != title]
            self.local = [title]
            self.pending = {title}
            self.tombstones |= set(displaced)
            self.tombstones.discard(title)
            self.queue.append(("add", title))
            self.queue += [("remove", t) for t in displaced]
        self.version += 1

    def seed(self, remote):
        if all(r in self.tombstones for r in remote):
            self.pending |= set(self.local)

    def adopt(self, remote):
        mine = [t for t in self.local if t in self.pending]
        merged = mine + [r for r in remote if r not in self.tombstones and r not in mine]
        self.local = merged[:1]
        if merged[1:]:
            self.tombstones |= set(merged[1:])
            self.pending &= set(self.local)
            self.version += 1

    merge_response = adopt


class MovesPhone(_KeyedPhone):
    def tap(self, slug):
        if slug in self.local:
            self.local.remove(slug)
            self.pending.discard(slug)
            self.tombstones.add(slug)
            self.queue.append(("remove", slug))
        else:
            self.local.append(slug)
            self.pending.add(slug)
            self.tombstones.discard(slug)
            self.queue.append(("add", slug))
        self.version += 1

    def seed(self, remote):
        self.pending |= set(self.local) - set(remote)

    def adopt(self, remote):
        self.local = sorted((set(remote) - self.tombstones) | self.pending)

    def merge_response(self, response):
        self.local = sorted(set(self.local) | (set(response) - self.tombstones))


class SavedTopicPhone(_Phone):
    """MoneyMoveBookmarkStore: one value, a queue whose items push whatever is unsynced."""

    def __init__(self, server, saved=None, online=True):
        super().__init__(server, online)
        self.saved = saved
        self.needs_push = False
        self.removals = set()
        self.maybe_on_server = {saved} if saved else set()

    def tap(self, slug):
        if self.saved == slug:
            self.saved = None
            self.removals = self.maybe_on_server | {slug}
            self.needs_push = False
        else:
            self.saved = slug
            self.needs_push = True
            self.removals = set()
        self.version += 1
        self.queue += self.unsynced()

    def unsynced(self):
        if self.needs_push:
            return [("set", self.saved)]
        return [("remove", s) for s in sorted(self.removals)]

    def still_wanted(self, write):
        kind, slug = write
        return (self.needs_push and self.saved == slug) if kind == "set" else slug in self.removals

    def before_send(self, write):
        if write[0] == "set":
            self.maybe_on_server.add(write[1])

    def transmit(self, write):
        kind, slug = write
        return (self.server.put(slug) if kind == "set" else self.server.remove(slug),)

    def on_response(self, write, token, response):
        kind, slug = write
        (held,) = response
        current = token == self.version
        if kind == "set":
            if current and held is not None:
                self.needs_push = False
                self.maybe_on_server = {held}
                self.saved = held
            return
        if current:
            self.maybe_on_server = {held} if held else set()
        if slug in self.removals:
            self.removals.discard(slug)
            self.version += 1

    def start_get(self):
        self.got = None
        if self.needs_push or self.removals:
            self.queue += self.unsynced()
        elif self.online:
            self.got = (self.version, (self.server.get(),))

    def on_get(self, response):
        (held,) = response
        self.maybe_on_server = {held} if held else set()
        self.saved = held


# ── Book bookmark, two phones ──────────────────────────────────────────────────


def _two_synced(phone_cls, key):
    server = ListServer(key)
    return server, phone_cls(server, [key]), phone_cls(server, [key])


def test_a_newer_book_bookmark_survives_the_other_phone_launching():
    server, a, b = _two_synced(BookPhone, "X")
    b.tap("Y")
    b.drain()
    assert server.rows == ["Y"]

    for _ in range(3):
        a.hydrate()
        b.hydrate()
    assert (server.rows, a.local, b.local) == (["Y"], ["Y"], ["Y"])
    assert not a.tombstones and not a.pending


def test_a_book_re_bookmarked_before_its_delete_landed_wins_on_the_other_phone(monkeypatch):
    """2026-12-21. Phone A displaces X with Y, the DELETE of X fails offline, then the reader
    taps X again: X's row was never deleted, so the POST meets an existing row. When that
    re-add kept the row's OLD time, the server listed Y first; phone B adopted Y as the newest
    bookmark and DELETEd X, and phone A then DELETEd Y: the last tap was lost on BOTH phones.
    The re-add now re-stamps the row, so X heads the list everywhere."""
    def run():
        server, a, b = _two_synced(BookPhone, "X")
        a.tap("Y")
        a.send_next()
        a.land()                   # POST Y landed: the server holds [Y, X]
        a.online = False
        a.drain()                  # the DELETE of X fails: X stays tombstoned on A
        a.tap("X")                 # the reader changes their mind, still offline
        a.online = True
        a.send_next()
        a.land()                   # POST X meets X's existing row
        b.hydrate()                # the other phone reads in between
        for _ in range(3):
            a.hydrate()
            b.hydrate()
        return server.rows, a.local, b.local

    assert run() == (["X"], ["X"], ["X"])
    # The old server (an existing row keeps its time) loses the last tap on both phones.
    monkeypatch.setattr(BookPhone, "REFRESH_ON_READD", False)
    assert run() != (["X"], ["X"], ["X"])


def test_a_book_bookmark_removed_on_one_phone_stays_removed():
    server, a, b = _two_synced(BookPhone, "X")
    b.tap("X")
    b.drain()
    a.hydrate()
    b.hydrate()
    assert (server.rows, a.local, b.local) == ([], [], [])


def test_the_other_phone_reading_between_the_add_and_the_delete_keeps_the_new_book():
    server, a, b = _two_synced(BookPhone, "X")
    b.tap("Y")
    b.send_next()
    b.land()                       # server briefly holds both
    assert server.rows == ["Y", "X"]
    a.hydrate()
    b.drain()
    a.hydrate()
    assert (server.rows, a.local, b.local) == (["Y"], ["Y"], ["Y"])


def test_an_offline_bookmark_is_pushed_once_online_even_over_a_server_value():
    server = ListServer("X")
    a = BookPhone(server, ["X"], online=False)
    a.tap("Z")
    a.drain()
    a.hydrate()
    assert a.local == ["Z"] and server.rows == ["X"]
    a.online = True
    a.hydrate()
    assert (server.rows, a.local, a.pending, a.tombstones) == (["Z"], ["Z"], set(), set())


def test_an_add_answered_200_without_the_row_is_retried():
    server = ListServer()
    a = BookPhone(server)
    server.swallow_inserts = True
    a.tap("X")
    a.drain()
    assert a.local == ["X"] and a.pending == {"X"}
    server.swallow_inserts = False
    a.hydrate()
    assert server.rows == ["X"] and a.pending == set()


def test_an_add_whose_response_was_lost_is_confirmed_by_the_next_get():
    server = ListServer()
    a = BookPhone(server)
    a.tap("X")
    a.send_next()
    a.lose_response()
    a.hydrate()
    assert a.pending == set()
    # ... so a removal made elsewhere afterwards is respected, not re-pushed.
    server.remove("X")
    a.hydrate()
    assert (server.rows, a.local) == ([], [])


def test_a_get_that_read_before_the_add_cannot_drop_it_after_the_add_confirmed():
    for phone in (BookPhone(ListServer()), MovesPhone(ListServer())):
        phone.tap("X")
        phone.start_get()          # reads []
        phone.drain()              # POST confirmed, X no longer pending
        phone.finish_get()         # the old [] lands last
        assert phone.local == ["X"], type(phone).__name__


@pytest.mark.parametrize(
    "local, tombstones, remote, want",
    [
        (["X"], (), ["X"], ["X"]),       # synced before the update
        (["X"], (), [], ["X"]),          # an offline add on the old build is not lost
        (["X"], ("Y",), ["Y"], ["X"]),   # ... nor one that had displaced the server's value
        (["X"], (), ["Y"], ["Y"]),       # a stale phone does not destroy the newer bookmark
        ([], (), ["Y"], ["Y"]),          # a new install
    ],
)
def test_first_launch_after_the_update_for_the_book_bookmark(local, tombstones, remote, want):
    server = ListServer(*remote)
    a = BookPhone(server, local, legacy=True, tombstones=tombstones)
    a.hydrate()
    a.hydrate()
    assert (a.local, server.rows) == (want, want)


# ── Money Moves completion, two phones ─────────────────────────────────────────


def test_an_article_unmarked_on_one_phone_stays_unmarked():
    server, a, b = _two_synced(MovesPhone, "S")
    b.tap("S")
    b.drain()
    a.hydrate()
    b.hydrate()
    assert (server.rows, a.local, b.local) == ([], [], [])


def test_offline_completions_merge_with_the_other_phones():
    server = ListServer("S")
    a = MovesPhone(server, ["S"], online=False)
    for slug in ("a", "b", "c"):
        a.tap(slug)
    a.drain()
    server.add("other")
    a.online = True
    a.hydrate()
    a.hydrate()
    assert a.local == sorted(server.rows) == ["S", "a", "b", "c", "other"]
    assert a.pending == set()


def test_first_launch_after_the_update_keeps_offline_completions_then_stops_resurrecting():
    server = ListServer("S")
    a = MovesPhone(server, ["S", "offline"], legacy=True)
    a.hydrate()
    assert sorted(server.rows) == ["S", "offline"]
    server.remove("S")             # un-marked on the other phone, after the update
    a.hydrate()
    assert (a.local, server.rows) == (["offline"], ["offline"])


def test_a_slug_unmarked_while_the_reconcile_queue_runs_is_not_pushed_back():
    server = ListServer()
    a = MovesPhone(server, online=False)
    a.tap("a")
    a.tap("z")
    a.drain()
    a.online = True
    a.start_get()
    a.finish_get()                 # queues a, then z
    a.send_next()                  # POST a on the wire
    a.tap("z")                     # the user un-marks z
    a.land()
    a.drain()
    a.hydrate()
    assert (server.rows, a.local) == (["a"], ["a"])


def test_a_failed_unmark_survives_a_hydrate_and_is_retried():
    server = ListServer("S")
    a = MovesPhone(server, ["S"], online=False)
    a.tap("S")
    a.drain()
    a.online = True
    a.hydrate()
    assert (server.rows, a.local, a.tombstones) == ([], [], set())


# ── Saved Money Move topic ─────────────────────────────────────────────────────


def test_a_topic_displaced_offline_does_not_come_back_when_the_save_is_undone():
    server = SlotServer("W")
    a = SavedTopicPhone(server, "W", online=False)
    a.tap("X")
    a.drain()
    a.tap("X")
    a.drain()
    a.online = True
    for _ in range(3):
        a.hydrate()
    assert (server.value, a.saved) == (None, None)


def test_an_explicit_unsave_is_kept_through_a_save_undone_offline():
    server = SlotServer("W")
    a = SavedTopicPhone(server, "W", online=False)
    for slug in ("W", "X", "X"):
        a.tap(slug)
        a.drain()
    a.online = True
    for _ in range(3):
        a.hydrate()
    assert (server.value, a.saved) == (None, None)


def test_every_topic_sent_without_an_answer_is_cleared():
    server = SlotServer("W")
    a = SavedTopicPhone(server, "W")
    a.tap("X")
    a.send_next()
    a.lose_response()              # X landed, the phone does not know
    a.online = False
    a.tap("Y")
    a.drain()
    a.tap("Y")
    a.drain()
    a.online = True
    for _ in range(3):
        a.hydrate()
    assert (server.value, a.saved) == (None, None)


def test_an_unsave_never_deletes_a_topic_this_phone_has_not_seen():
    server = SlotServer("W")
    a = SavedTopicPhone(server, "W")
    server.put("N")                # saved on the other phone
    a.tap("W")
    a.drain()
    assert server.value == "N"
    a.hydrate()
    assert a.saved == "N"


# ── Any tap sequence ───────────────────────────────────────────────────────────


def _keyed_state(server):
    return sorted(server.rows)


@pytest.mark.parametrize("phone_cls", [BookPhone, MovesPhone, SavedTopicPhone])
def test_on_one_phone_the_last_tap_always_wins(phone_cls):
    """Random taps, half-finished requests, lost responses, offline spells and GETs."""
    for seed in range(1500):
        rng = random.Random(seed)
        server = SlotServer() if phone_cls is SavedTopicPhone else ListServer()
        phone = phone_cls(server)
        want = None if phone_cls is SavedTopicPhone else []
        for _ in range(rng.randint(1, 14)):
            move = rng.random()
            if move < 0.4:
                key = rng.choice("XYZ")
                phone.tap(key)
                if phone_cls is SavedTopicPhone:
                    want = None if want == key else key
                elif phone_cls is BookPhone:
                    want = [] if want == [key] else [key]
                else:
                    want = sorted(set(want) ^ {key})
            elif move < 0.55 and phone.queue and not phone.sent:
                phone.send_next()
            elif move < 0.7 and phone.sent:
                rng.choice([phone.land, phone.lose_response])()
            elif move < 0.8 and phone.got is None:
                phone.start_get()
            elif move < 0.9 and phone.got is not None:
                phone.finish_get()
            elif move >= 0.9:
                phone.online = not phone.online
            assert (phone.saved if phone_cls is SavedTopicPhone else sorted(phone.local)) == want, seed
        phone.online = True
        phone.finish_get()
        phone.drain()
        for _ in range(3):
            phone.hydrate()
        if phone_cls is SavedTopicPhone:
            assert (phone.saved, server.value) == (want, want), seed
        else:
            assert (sorted(phone.local), _keyed_state(server)) == (want, want), seed


@pytest.mark.parametrize("phone_cls", [BookPhone, MovesPhone, SavedTopicPhone])
def test_two_phones_always_settle_on_the_same_answer(phone_cls):
    for seed in range(1500):
        rng = random.Random(seed)
        server = SlotServer() if phone_cls is SavedTopicPhone else ListServer()
        phones = [phone_cls(server), phone_cls(server)]
        for _ in range(rng.randint(2, 14)):
            phone = rng.choice(phones)
            move = rng.random()
            if move < 0.5:
                phone.tap(rng.choice("XYZ"))
                if rng.random() < 0.7:
                    phone.drain()
            elif move < 0.8:
                phone.drain()
                phone.hydrate()
            else:
                phone.online = not phone.online
        for phone in phones:
            phone.online = True
            phone.drain()
        for _ in range(4):
            for phone in phones:
                phone.hydrate()
        if phone_cls is SavedTopicPhone:
            assert phones[0].saved == phones[1].saved == server.value, seed
        else:
            settled = _keyed_state(server)
            assert sorted(phones[0].local) == sorted(phones[1].local) == settled, seed
            for phone in phones:
                assert not phone.pending and not phone.tombstones, seed


# ══ 2. The Swift the model mirrors ═════════════════════════════════════════════


def _strip_comments(src: str) -> str:
    out = []
    for line in src.splitlines():
        if line.strip().startswith("//"):
            continue
        out.append(re.sub(r"\s//.*$", "", line))
    return "\n".join(out)


def _block(path: Path, header: str) -> str:
    """Brace-balanced body of one declaration, comments stripped, whitespace collapsed."""
    src = _strip_comments(path.read_text(encoding="utf-8"))
    assert src.count(header) == 1, f"{path.name}: {header!r} found {src.count(header)} times"
    open_brace = src.index("{", src.index(header))
    depth = 0
    for i in range(open_brace, len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return re.sub(r"\s+", " ", src[open_brace : i + 1])
    pytest.fail(f"unbalanced braces after {header!r}")


def _in_order(block: str, *needles: str) -> None:
    at = -1
    for needle in needles:
        found = block.find(needle, at + 1)
        assert found != -1, f"{needle!r} is missing or out of order in: {block}"
        at = found


def test_the_book_merge_keeps_only_unconfirmed_adds_against_the_server():
    merge = _block(_BOOKMARKS, "private func merge(_ remote: [String])")
    assert "remote.filter { !pendingRemovals.contains($0) }" in merge
    assert "let pendingLocal = bookmarkedTitles.filter { pendingAdds.contains($0) }" in merge, (
        "keeping a title just because the server lacks it re-creates the two-phone revert"
    )
    assert "let merged = pendingLocal + effectiveRemote" in merge


def test_the_moves_hydrate_drops_what_another_phone_unmarked():
    adopt = _block(_MOVES, "private func adopt(_ remote: Set<String>)")
    assert "remote.subtracting(pendingUncompleted).union(pendingCompleted)" in adopt
    hydrate = _block(_MOVES, "private func performHydrate() async")
    _in_order(
        hydrate, "token == localVersion", "seedLegacyPending(remote: remote)", "adopt(remote)",
        "retireConfirmedWrites(remote: remote)", "pushUnsynced(remote: remote)",
    )
    assert "merge(" not in hydrate, "a union in the hydrate brings back an un-marked article"


@pytest.mark.parametrize(
    "path, expected",
    [
        (_BOOKMARKS, "bookmarkedTitles.filter { pendingAdds.contains($0) && !remote.contains($0) }"),
        (_MOVES, "let unsynced = pendingCompleted.subtracting(remote)"),
    ],
)
def test_only_unconfirmed_adds_are_re_pushed(path, expected):
    push = _block(path, "private func pushUnsynced(remote: Set<String>) async")
    assert expected in push, "re-pushing everything the server lacks undoes the other phone"


@pytest.mark.parametrize(
    "path, pending, listed, add, remove",
    [
        (_BOOKMARKS, "pendingAdds", "resp.bookmarks", "pushAdd", "pushRemove"),
        (_MOVES, "pendingCompleted", "resp.keys", "pushCompletion", "pushUncompletion"),
    ],
)
def test_an_add_is_confirmed_by_being_listed_and_then_bumps_the_version(
    path, pending, listed, add, remove
):
    key = "key" if path == _BOOKMARKS else "slug"
    tombstones = "pendingRemovals" if path == _BOOKMARKS else "pendingUncompleted"
    body = _block(path, f"private func {add}(_ {key}: String) async")
    _in_order(
        body,
        f"guard {pending}.contains({key}) else {{ return }}",     # re-checked at its turn
        "let token = localVersion",                               # ... and only then snapshotted
        "guard epoch == LearnIdentityEpoch.current else { return }",
        "if token == localVersion { merge(",
        f"guard {listed}.contains({key}) else {{",
        f"if {pending}.remove({key}) != nil {{ bumpLocalVersion()",
    )
    body = _block(path, f"private func {remove}(_ {key}: String) async")
    _in_order(
        body, f"guard {tombstones}.contains({key}) else {{ return }}", "let token = localVersion",
        "guard epoch == LearnIdentityEpoch.current else { return }",
        f"if {tombstones}.remove({key}) != nil {{ bumpLocalVersion()",
    )


@pytest.mark.parametrize("path", [_BOOKMARKS, _MOVES])
def test_a_get_never_retires_a_write_that_is_still_queued(path):
    body = _block(path, "private func retireConfirmedWrites(remote: Set<String>)")
    assert "{ !remote.contains($0) && inFlightPushes[$0] == nil }" in body
    assert "{ remote.contains($0) && inFlightPushes[$0] == nil }" in body


@pytest.mark.parametrize("path", [_BOOKMARKS, _MOVES])
def test_writes_go_out_one_at_a_time(path):
    queue = _block(path, "private func enqueueWrite(")
    _in_order(
        queue, "let previous = writeChain", "let epoch = LearnIdentityEpoch.current",
        "beginPush(", "await previous.value",
        "if epoch == LearnIdentityEpoch.current { await write() }", "endPush(",
        "writeChain = task",
    )
    src = _strip_comments(path.read_text(encoding="utf-8"))
    sends = re.findall(r"(?:await |\.)(push(?:Add|Remove|Completion|Uncompletion))\(", src)
    queued = re.findall(
        r"enqueueWrite\(\w+\) \{ await self\.(push(?:Add|Remove|Completion|Uncompletion))\(", src
    )
    assert len(queued) >= 4 and sorted(sends) == sorted(queued), (
        "a push sent outside the queue can overtake an earlier one and undo the last tap"
    )


def test_saved_topic_pushes_go_out_one_at_a_time():
    queue = _block(_MOVE_BOOKMARK, "private func enqueuePush()")
    _in_order(
        queue, "let previous = writeChain", "let epoch = LearnIdentityEpoch.current",
        "await previous.value", "guard epoch == LearnIdentityEpoch.current else { return }",
        "await self.pushUnsynced()", "writeChain = task",
    )
    src = _strip_comments(_MOVE_BOOKMARK.read_text(encoding="utf-8"))
    assert len(re.findall(r"(?<!func )pushUnsynced\(\)", src)) == 1, "pushUnsynced has a second caller"


def test_an_undone_save_also_clears_the_topic_it_displaced():
    toggle = _block(_MOVE_BOOKMARK, "func toggle(slug: String)")
    assert "pendingRemovals = mayBeOnServer.union([s])" in toggle
    send = _block(_MOVE_BOOKMARK, "private func pushSet(_ slug: String) async")
    _in_order(send, "mayBeOnServer.insert(slug)", "apiClient.request(", "noteServerHolds(saved)")
    init = _block(_MOVE_BOOKMARK, "init(apiClient: APIClient = .shared, defaults")
    assert "defaults.string(forKey: Self.legacyPendingRemovalKey)" in init, (
        "an un-save queued by the previous build would be forgotten"
    )


@pytest.mark.parametrize(
    "path, fields",
    [
        (_BOOKMARKS, ("pendingAdds", "pendingRemovals")),
        (_MOVES, ("pendingCompleted", "pendingUncompleted")),
    ],
)
def test_sign_out_clears_the_pending_writes(path, fields):
    reset = _block(path, "func reset()")
    guard = reset[: reset.index("else { return }")]
    for field in fields:
        assert f"!{field}.isEmpty" in guard, f"{field} leaks into the next account's first sync"
        assert f"{field}.removeAll()" in reset
    assert reset.index("writeChain = nil") < reset.index("guard "), (
        "a stalled write of the old account must never delay the new one's"
    )
    persist = _block(path, "private func persistLocal()")
    for field in fields:
        assert f"Array({field})" in persist, f"{field} does not survive a relaunch"


def test_sign_out_clears_the_saved_topics_memory():
    reset = _block(_MOVE_BOOKMARK, "func reset()")
    guard = reset[reset.index("guard ") : reset.index("else { return }")]
    assert "hasUnsyncedWrite" in guard and "!mayBeOnServer.isEmpty" in guard
    for cleared in ("pendingRemovals = []", "mayBeOnServer = []", "needsPush = false"):
        assert cleared in reset
    assert reset.index("writeChain = nil") < reset.index("guard ")


@pytest.mark.parametrize(
    "path, seed, rule",
    [
        (_BOOKMARKS, "private func seedLegacyAdds(remote: [String])",
         "if remote.allSatisfy({ pendingRemovals.contains($0) }) { pendingAdds.formUnion(bookmarkedTitles) }"),
        (_MOVES, "private func seedLegacyPending(remote: Set<String>)",
         "pendingCompleted.formUnion(completed.subtracting(remote))"),
    ],
)
def test_the_first_sync_after_the_update_seeds_once(path, seed, rule):
    body = _block(path, seed)
    _in_order(body, "guard needsLegacySeed else { return }", "needsLegacySeed = false", rule, "persistLocal()")
    assert "(!needsLegacySeed, forKey:" in _block(path, "private func persistLocal()")


@pytest.mark.parametrize("path", [_BOOKMARKS, _MOVES, _MOVE_BOOKMARK, _BOOKS, _JOURNEY])
def test_a_hydrate_never_joins_the_previous_accounts(path):
    body = _block(path, "func hydrate() async")
    _in_order(
        body, "let epoch = LearnIdentityEpoch.current",
        "if let running = hydrateTask, !running.isCancelled, hydrateEpoch == epoch {",
        "await self.performHydrate()",
        "if self.hydrateEpoch == epoch { self.hydrateTask = nil }",
        "hydrateTask = task", "hydrateEpoch = epoch", "await task.value",
    )


def test_the_journey_screen_follows_progress_that_lands_late():
    init = _block(_JOURNEY_VM, "init()")
    _in_order(
        init, "loadData()", "JourneyProgressStore.shared.$completedTitles", ".receive(on: RunLoop.main)",
        "guard let self, !self.showLessonStory else { return }", "self.rebuildJourney()",
        ".store(in: &cancellables)",
    )
    # The skipped rebuild is made up for when the story closes.
    assert "rebuildJourney()" in _block(_JOURNEY_VM, "func lessonStoryDidClose()")
