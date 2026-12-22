"""No API request or response is written to the phone's URL cache — pinned from the Swift source.

Security audit IOS-SEC-1 / IOS-SEC-2 (2026-12-21): `APIClient` sent every call through
`URLSession.shared`, whose disk cache (`URLCache.shared`, 128 MB, Library/Caches/Cache.db) kept
the stored REQUEST of `POST /auth/login` (the plain-text password), `/auth/refresh` responses
(refresh and access tokens), chat transcripts and holdings. Nothing cleared it at sign-out,
account switch or deletion. The fix, pinned here:

* `APIClient`'s default session is its own, built by `makeSession()` with `urlCache = nil` and a
  cache-ignoring request policy — never `.shared` (which keeps its cache for images);
* the session-end funnel `AppState.discardDataForEndedSession()` purges `URLCache.shared`
  (auth.md §7: a device-global store is cleared when a session ends);
* the first launch of a fixed build purges what an older build left, once
  (`purgeLegacyAPICacheOnce()`, after `configureImageCache()` so it purges the same store).

The server half (`Cache-Control: no-store` on `/api/`) is pinned in
test_cors_and_security_headers.py.

testing.md §3: comments stripped string-aware, scans brace-bound, mutation-tested by hand.
"""

from __future__ import annotations

from pathlib import Path

from test_ios_chat_web_sources import _decl_block, _norm, _strip_comments

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_CLIENT = _IOS / "Core/Services/APIClient.swift"
_APP_STATE = _IOS / "Core/State/AppState.swift"
_APP = _IOS / "iosApp.swift"


def _code(path: Path) -> str:
    assert path.exists(), f"{path} moved — update this guard, do not delete it"
    return _strip_comments(path.read_text(encoding="utf-8"))


def _client() -> str:
    return _decl_block(_code(_CLIENT), "actor APIClient")


def test_the_api_client_session_has_no_url_cache():
    client = _client()
    make = _norm(_decl_block(client, "nonisolated static func makeSession() -> URLSession"))
    assert "let config = URLSessionConfiguration.default" in make
    assert "config.urlCache = nil" in make, "the API session writes to the URL cache again"
    assert "config.requestCachePolicy = .reloadIgnoringLocalCacheData" in make
    assert "return URLSession(configuration: config)" in make


def test_the_default_session_is_the_cache_free_one():
    client = _norm(_client())
    assert "init(session: URLSession = APIClient.makeSession())" in client
    assert "URLSession.shared" not in client, "an API call goes through the shared (caching) session"
    assert "= .shared)" not in client


def test_the_session_end_funnel_purges_the_url_cache():
    funnel = _norm(_decl_block(_code(_APP_STATE), "private func discardDataForEndedSession()"))
    assert "URLCache.shared.removeAllCachedResponses()" in funnel


def test_a_fixed_build_purges_what_an_older_build_left_once():
    app = _code(_APP)
    purge = _norm(_decl_block(app, "private func purgeLegacyAPICacheOnce()"))
    assert "guard !UserDefaults.standard.bool(forKey: key) else { return }" in purge
    assert purge.index("URLCache.shared.removeAllCachedResponses()") < purge.index(
        "UserDefaults.standard.set(true, forKey: key)"), "the flag is set before the purge ran"
    init = _norm(_decl_block(app, "init()"))
    assert "configureImageCache() purgeLegacyAPICacheOnce()" in init, (
        "the purge must run right after the image cache is configured (the same store)")


def test_the_scans_are_not_vacuous():
    """The blocks the tests read are the real declarations, not an empty match."""
    assert len(_client()) > 5_000
    assert "LearnIdentityEpoch.bump()" in _decl_block(_code(_APP_STATE),
                                                      "private func discardDataForEndedSession()")
