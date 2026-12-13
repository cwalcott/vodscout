import concurrent.futures
import json
import time

import pytest

from vodscout import fetcher
from vodscout.config import Config
from vodscout.fetcher import (
    _scan_third_party,
    _vod_id_from_url,
    cached_vods,
    parse_selection,
    remove_cached_meta,
    write_remote_meta,
)


@pytest.mark.parametrize(
    "input,expected",
    [
        ("https://www.twitch.tv/videos/2334567890", "2334567890"),
        ("https://twitch.tv/videos/2334567890", "2334567890"),
        ("2334567890", "2334567890"),
        ("  2334567890  ", "2334567890"),
    ],
)
def test_vod_id_from_url_valid(input, expected):
    assert _vod_id_from_url(input) == expected


@pytest.mark.parametrize(
    "bad_input",
    [
        "not_a_vod",
        "https://twitch.tv/streamer_name",
        "",
        "abc123",
    ],
)
def test_vod_id_from_url_invalid(bad_input):
    with pytest.raises(ValueError, match="Cannot parse VOD ID"):
        _vod_id_from_url(bad_input)


@pytest.mark.parametrize(
    "text,count,expected",
    [
        ("", 5, []),
        ("all", 3, [0, 1, 2]),
        ("ALL", 3, [0, 1, 2]),
        ("1", 5, [0]),
        ("1,3,5", 5, [0, 2, 4]),
        ("1 3  5", 5, [0, 2, 4]),
        ("3, 1", 5, [0, 2]),  # sorted
        ("2,2,2", 5, [1]),  # deduped
    ],
)
def test_parse_selection_valid(text, count, expected):
    assert parse_selection(text, count) == expected


@pytest.mark.parametrize(
    "text,count",
    [
        ("0", 5),
        ("6", 5),
        ("abc", 5),
        ("1,x", 5),
    ],
)
def test_parse_selection_invalid(text, count):
    with pytest.raises(ValueError):
        parse_selection(text, count)


@pytest.mark.parametrize(
    "text,known,expected",
    [
        ("catJAM Pepega lol", {"catJAM", "Pepega"}, ["catJAM", "Pepega"]),
        ("catJAM catJAM catJAM", {"catJAM"}, ["catJAM", "catJAM", "catJAM"]),
        ("nothing here", {"catJAM"}, []),
        ("", {"catJAM"}, []),
        ("plain text only", set(), []),
        # whole-token match only — substrings don't count
        ("catJAMMER", {"catJAM"}, []),
    ],
)
def test_scan_third_party(text, known, expected):
    assert _scan_third_party(text, known) == expected


def _remote_row(vid):
    return {
        "id": vid,
        "title": f"title {vid}",
        "user_login": "shroud",
        "created_at": "2026-06-20T00:00:00Z",
        "duration_seconds": 3600,
    }


def test_cached_vods_excludes_downloaded_and_reads_sidecar(tmp_path):
    config = Config(chat_dir=tmp_path)
    streamer_dir = tmp_path / "shroud"
    streamer_dir.mkdir()
    write_remote_meta(streamer_dir, _remote_row("111"))  # downloaded below
    write_remote_meta(streamer_dir, _remote_row("222"))  # cache-only
    (streamer_dir / "111.txt").write_text("")  # 111 is downloaded

    result = cached_vods("shroud", config)
    assert [v["id"] for v in result] == ["222"]
    assert result[0]["title"] == "title 222"
    assert result[0]["duration_seconds"] == 3600


def test_cached_vods_no_dir(tmp_path):
    assert cached_vods("nobody", Config(chat_dir=tmp_path)) == []


def test_cached_vods_skips_unreadable_sidecar(tmp_path):
    config = Config(chat_dir=tmp_path)
    streamer_dir = tmp_path / "shroud"
    streamer_dir.mkdir()
    (streamer_dir / "222.meta.json").write_text("{not valid json")
    write_remote_meta(streamer_dir, _remote_row("333"))

    assert [v["id"] for v in cached_vods("shroud", config)] == ["333"]


def test_remove_cached_meta(tmp_path):
    streamer_dir = tmp_path / "shroud"
    streamer_dir.mkdir()
    write_remote_meta(streamer_dir, _remote_row("222"))
    meta_path = streamer_dir / "222.meta.json"
    assert json.loads(meta_path.read_text())["id"] == "222"

    remove_cached_meta(streamer_dir, "222")
    assert not meta_path.exists()
    remove_cached_meta(streamer_dir, "222")  # idempotent — no error when missing


def test_fetch_by_url_on_progress_drives_hook_no_rich(tmp_path, monkeypatch):
    config = Config(chat_dir=tmp_path)
    monkeypatch.setattr(
        fetcher,
        "_video_metadata",
        lambda vid: {
            "title": "T",
            "lengthSeconds": 100,
            "publishedAt": "2026-06-22T00:00:00Z",
            "owner": {"login": "shroud", "id": "42"},
        },
    )
    monkeypatch.setattr(fetcher, "_third_party_emotes", lambda uid, sc=None: set())
    msgs = [
        {"time": 10, "user": "a", "msg": "hi"},
        {"time": 90, "user": "b", "msg": "yo"},
    ]
    monkeypatch.setattr(fetcher, "_iter_messages", lambda session, vid, tp: iter(msgs))

    seen: list[tuple[int, int | None]] = []
    out = fetcher.fetch_by_url(
        "123", config, on_progress=lambda d, t: seen.append((d, t))
    )

    assert out == tmp_path / "shroud" / "123.txt"
    assert out.read_text().splitlines() == [
        json.dumps(m, ensure_ascii=False) for m in msgs
    ]
    # Hook called once per message with (completed_seconds, total_seconds).
    assert seen == [(10, 100), (90, 100)]
    assert (tmp_path / "shroud" / "123.meta.json").exists()


def test_fetch_by_url_cancel_aborts_and_cleans_tmp(tmp_path, monkeypatch):
    config = Config(chat_dir=tmp_path)
    monkeypatch.setattr(
        fetcher,
        "_video_metadata",
        lambda vid: {
            "title": "T",
            "lengthSeconds": 100,
            "publishedAt": "",
            "owner": {"login": "shroud", "id": "42"},
        },
    )
    monkeypatch.setattr(fetcher, "_third_party_emotes", lambda uid, sc=None: set())
    msgs = [{"time": t, "user": "a", "msg": "hi"} for t in (10, 20, 30, 40)]
    monkeypatch.setattr(fetcher, "_iter_messages", lambda session, vid, tp: iter(msgs))

    n = {"calls": 0}

    def should_cancel():
        n["calls"] += 1
        return n["calls"] > 3  # let a couple messages write, then cancel

    with pytest.raises(fetcher.DownloadCancelled):
        fetcher.fetch_by_url("123", config, should_cancel=should_cancel)

    sdir = tmp_path / "shroud"
    assert not (sdir / "123.txt").exists()  # no partial log committed
    assert not (sdir / "123.tmp").exists()  # temp file cleaned up
    assert not (sdir / "123.meta.json").exists()  # meta only written on success


def test_fetch_by_url_no_messages_writes_nothing(tmp_path, monkeypatch):
    config = Config(chat_dir=tmp_path)
    monkeypatch.setattr(
        fetcher,
        "_video_metadata",
        lambda vid: {
            "title": "T",
            "lengthSeconds": 100,
            "publishedAt": "",
            "owner": {"login": "shroud", "id": "42"},
        },
    )
    monkeypatch.setattr(fetcher, "_third_party_emotes", lambda uid, sc=None: set())
    monkeypatch.setattr(fetcher, "_iter_messages", lambda session, vid, tp: iter([]))

    with pytest.raises(ValueError, match="No chat messages"):
        fetcher.fetch_by_url("123", config, on_progress=lambda d, t: None)
    # The tmp file is cleaned up and no log is left behind.
    assert not (tmp_path / "shroud" / "123.txt").exists()
    assert not (tmp_path / "shroud" / "123.tmp").exists()


def _chat_page(timestamp=None, page_info=None):
    edges = []
    if timestamp is not None:
        edges.append(
            {
                "cursor": str(timestamp),
                "node": {
                    "contentOffsetSeconds": timestamp,
                    "commenter": {"login": "viewer"},
                    "message": {"fragments": [{"text": "hello"}]},
                },
            }
        )
    return {"video": {"comments": {"edges": edges, "pageInfo": page_info or {}}}}


@pytest.mark.parametrize("page_info", [{"hasNextPage": True}, {}])
def test_incomplete_pagination_discards_partial_download(
    tmp_path, monkeypatch, page_info
):
    monkeypatch.setattr(
        fetcher, "_video_metadata", lambda _: {"owner": {"login": "shroud"}}
    )
    monkeypatch.setattr(fetcher.time, "sleep", lambda _: None)
    pages = iter(
        [_chat_page(10, {"hasNextPage": True})] + [_chat_page(page_info=page_info)] * 3
    )
    monkeypatch.setattr(fetcher, "_gql_post", lambda *_: next(pages))

    with pytest.raises(ValueError, match="Incomplete chat download.*Please retry"):
        fetcher.fetch_by_url("123", Config(tmp_path), on_progress=lambda *_: None)

    assert not (tmp_path / "shroud" / "123.txt").exists()
    assert not (tmp_path / "shroud" / "123.tmp").exists()
    assert not (tmp_path / "shroud" / "123.meta.json").exists()


def test_pagination_recovers_from_empty_pages_at_same_cursor(monkeypatch):
    monkeypatch.setattr(fetcher.time, "sleep", lambda _: None)
    pages = iter(
        [
            _chat_page(10, {"hasNextPage": True}),
            _chat_page(page_info={"hasNextPage": True}),
            _chat_page(page_info={"hasNextPage": True}),
            _chat_page(20, {"hasNextPage": False}),
        ]
    )
    variables = []

    def gql_post(session, payload):
        variables.append(payload["variables"])
        return next(pages)

    monkeypatch.setattr(fetcher, "_gql_post", gql_post)
    assert [m["time"] for m in fetcher._iter_messages(None, "123")] == [10, 20]
    assert [v.get("cursor") for v in variables] == [None, "10", "10", "10"]


@pytest.mark.parametrize("has_messages", [False, True])
def test_explicit_terminal_empty_page_ends_pagination(monkeypatch, has_messages):
    monkeypatch.setattr(fetcher, "_CHAT_REQUEST_INTERVAL", 0.0)
    pages = iter(
        ([_chat_page(10, {"hasNextPage": True})] if has_messages else [])
        + [_chat_page(page_info={"hasNextPage": False})]
    )
    monkeypatch.setattr(fetcher, "_gql_post", lambda *_: next(pages))
    assert [m["time"] for m in fetcher._iter_messages(None, "123")] == (
        [10] if has_messages else []
    )


def test_throttled_empty_page_mid_vod_retries_and_recovers(monkeypatch):
    monkeypatch.setattr(fetcher, "_CHAT_REQUEST_INTERVAL", 0.0)
    sleeps = []
    monkeypatch.setattr(fetcher.time, "sleep", sleeps.append)
    pages = iter(
        [
            _chat_page(10, {"hasNextPage": True, "hasPreviousPage": False}),
            _chat_page(page_info={"hasNextPage": False, "hasPreviousPage": False}),
            _chat_page(20, {"hasNextPage": False, "hasPreviousPage": True}),
        ]
    )
    variables = []

    def gql_post(session, payload):
        variables.append(payload["variables"])
        return next(pages)

    monkeypatch.setattr(fetcher, "_gql_post", gql_post)
    assert [m["time"] for m in fetcher._iter_messages(None, "123")] == [10, 20]
    assert [v.get("cursor") for v in variables] == [None, "10", "10"]
    assert sleeps == [2.5]


def test_persistent_throttled_empty_pages_discard_partial_download(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(fetcher, "_CHAT_REQUEST_INTERVAL", 0.0)
    monkeypatch.setattr(
        fetcher, "_video_metadata", lambda _: {"owner": {"login": "shroud"}}
    )
    monkeypatch.setattr(fetcher.time, "sleep", lambda _: None)
    throttled = _chat_page(page_info={"hasNextPage": False, "hasPreviousPage": False})
    pages = iter([_chat_page(10, {"hasNextPage": True})] + [throttled] * 3)
    monkeypatch.setattr(fetcher, "_gql_post", lambda *_: next(pages))

    with pytest.raises(ValueError, match="Incomplete chat download.*Please retry"):
        fetcher.fetch_by_url("123", Config(tmp_path), on_progress=lambda *_: None)

    assert not (tmp_path / "shroud" / "123.txt").exists()
    assert not (tmp_path / "shroud" / "123.tmp").exists()
    assert not (tmp_path / "shroud" / "123.meta.json").exists()


def test_first_page_empty_vod_with_has_previous_false_does_not_retry(monkeypatch):
    monkeypatch.setattr(fetcher, "_CHAT_REQUEST_INTERVAL", 0.0)
    sleeps = []
    monkeypatch.setattr(fetcher.time, "sleep", sleeps.append)
    monkeypatch.setattr(
        fetcher,
        "_gql_post",
        lambda *_: _chat_page(
            page_info={"hasNextPage": False, "hasPreviousPage": False}
        ),
    )
    assert list(fetcher._iter_messages(None, "123")) == []
    assert sleeps == []


def test_concurrent_iter_messages_shares_request_pacing(monkeypatch):
    monkeypatch.setattr(fetcher, "_CHAT_REQUEST_INTERVAL", 0.04)
    monkeypatch.setattr(fetcher, "_last_chat_request", float("-inf"))

    by_vod = {
        "111": iter(
            [
                _chat_page(10, {"hasNextPage": True}),
                _chat_page(20, {"hasNextPage": True}),
                _chat_page(30, {"hasNextPage": False}),
            ]
        ),
        "222": iter(
            [
                _chat_page(15, {"hasNextPage": True}),
                _chat_page(25, {"hasNextPage": True}),
                _chat_page(35, {"hasNextPage": False}),
            ]
        ),
    }
    timestamps = []

    def gql_post(session, payload):
        timestamps.append(time.monotonic())
        return next(by_vod[payload["variables"]["videoID"]])

    monkeypatch.setattr(fetcher, "_gql_post", gql_post)

    def collect(vod_id):
        return [m["time"] for m in fetcher._iter_messages(None, vod_id)]

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(collect, "111")
        f2 = pool.submit(collect, "222")
        assert f1.result() == [10, 20, 30]
        assert f2.result() == [15, 25, 35]

    gaps = [b - a for a, b in zip(timestamps, timestamps[1:])]
    assert len(gaps) == 5
    assert all(gap >= 0.03 for gap in gaps)


def test_cancel_aborts_during_throttle_backoff(tmp_path, monkeypatch):
    monkeypatch.setattr(fetcher, "_CHAT_REQUEST_INTERVAL", 0.0)
    monkeypatch.setattr(
        fetcher, "_video_metadata", lambda _: {"owner": {"login": "shroud"}}
    )
    monkeypatch.setattr(fetcher, "_third_party_emotes", lambda uid, sc=None: set())
    pages = iter(
        [
            _chat_page(10, {"hasNextPage": True}),
            _chat_page(page_info={"hasNextPage": False, "hasPreviousPage": False}),
        ]
    )
    monkeypatch.setattr(fetcher, "_gql_post", lambda *_: next(pages))

    calls = 0

    def should_cancel():
        nonlocal calls
        calls += 1
        return calls >= 4  # cancel partway through the 2.5s backoff

    t0 = time.monotonic()
    with pytest.raises(fetcher.DownloadCancelled):
        fetcher.fetch_by_url(
            "123",
            Config(tmp_path),
            on_progress=lambda *_: None,
            should_cancel=should_cancel,
        )
    assert time.monotonic() - t0 < 1.0
    assert not (tmp_path / "shroud" / "123.tmp").exists()
