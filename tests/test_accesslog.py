"""Tests for the access log: no line for a health check that worked, no token anywhere.

The rules are pure functions and are tested as such. The logger itself is
compared with aiohttp's own, and then run in the real app on a loopback port,
as is the filter on what aiohttp writes about a request it refuses.

    PYTHONPATH=src python -m unittest discover -s tests
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime
import gc
import logging
import os
import pathlib
import re
import socket
import sys
import tempfile
import time
import unittest
import warnings
from collections.abc import Iterator
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import aiohttp  # noqa: E402
from aiohttp import web  # noqa: E402
from aiohttp.http import HttpVersion10  # noqa: E402
from aiohttp.http_exceptions import HttpProcessingError  # noqa: E402
from aiohttp.http_parser import HttpRequestParser, HttpRequestParserPy  # noqa: E402
from aiohttp.test_utils import make_mocked_request  # noqa: E402
from yarl import URL  # noqa: E402

from _support import free_port, until  # noqa: E402
from chat_cards import __main__ as entry  # noqa: E402
from chat_cards import server  # noqa: E402
from chat_cards.accesslog import (  # noqa: E402
    FILTERED_LOGGERS,
    REDACTED,
    SERVER_LOGGER,
    AccessLogger,
    TokenFilter,
    is_quiet_health_check,
    redact_query,
    redact_text,
)
from chat_cards.config import Config  # noqa: E402
from chat_cards.mock import MockCardSightClient  # noqa: E402

SECRET = "s3cret-one"
SECRET2 = "s3cret-two"

# The clock in the time field, which two loggers asked a moment apart may not
# agree on. The offset after it is compared as text.
CLOCK = re.compile(r"\[\d\d/\w{3}/\d{4}:\d\d:\d\d:\d\d (?=[+-]\d{4}\])")

# White space that a URL can hold as aiohttp reads it. In the request line, all
# of it but a space, through the pure-Python parser. In a header, all of it but
# \x0b and \x1c, which both parsers refuse there.
WHITE_SPACE = [" ", "\t", "\x0b", "\x1c", "\x85", "\xa0", "\u2028", "\u3000"]
HEADER_WHITE_SPACE = [space for space in WHITE_SPACE if space not in "\x0b\x1c"]

# The parsers this aiohttp has: its C parser where it was built with it, and the
# pure-Python one. Both are called HttpRequestParser; the module tells them apart.
PARSERS = {HttpRequestParser, HttpRequestParserPy}


@contextlib.contextmanager
def local_zone(zone: str) -> Iterator[None]:
    """The process in time zone ``zone``, a POSIX TZ string that needs no tz database."""
    before = os.environ.get("TZ")
    os.environ["TZ"] = zone
    time.tzset()
    try:
        yield
    finally:
        if before is None:
            del os.environ["TZ"]
        else:
            os.environ["TZ"] = before
        time.tzset()


def raw_request(target: bytes, *headers: bytes, version: bytes = b"HTTP/1.1") -> bytes:
    lines = [b"GET " + target + b" " + version, b"Host: box", *headers, b"Connection: close"]
    return b"\r\n".join(lines) + b"\r\n\r\n"


def in_two(raw: bytes, at: bytes) -> tuple[bytes, bytes]:
    """``raw`` as two reads, the second starting at the first ``at``."""
    cut = raw.index(at)
    return raw[:cut], raw[cut:]


def parsed(raw: bytes | tuple[bytes, ...], parser=HttpRequestParserPy):
    """The message one of aiohttp's parsers makes of ``raw``; a request it refuses raises.

    A tuple is fed to the parser one read at a time.
    """
    loop = asyncio.new_event_loop()
    try:
        parse = parser(mock.Mock(), loop, 2**16, max_line_size=8190, max_field_size=8190)
        messages = []
        for read in raw if isinstance(raw, tuple) else (raw,):
            messages += parse.feed_data(read)[0]
        return messages[0][0]
    finally:
        loop.close()


def same_text(ours: str, theirs: str) -> bool:
    return CLOCK.sub("[T ", ours) == CLOCK.sub("[T ", theirs)


class RedactQueryTests(unittest.TestCase):
    def test_nothing_to_hide(self) -> None:
        for text in ("/scan", "/scan?scale=1.15&history=8", "-", "", "http://box:8787/overlay", "/?"):
            with self.subTest(text):
                self.assertEqual(redact_query(text), text)

    def test_one(self) -> None:
        self.assertEqual(redact_query("/scan?token=" + SECRET), "/scan?token=REDACTED")

    def test_first_last_and_middle(self) -> None:
        self.assertEqual(redact_query(f"/overlay?token={SECRET}&scale=2"), "/overlay?token=REDACTED&scale=2")
        self.assertEqual(redact_query(f"/overlay?scale=2&token={SECRET}"), "/overlay?scale=2&token=REDACTED")
        self.assertEqual(
            redact_query(f"/overlay?scale=2&token={SECRET}&bg=1"), "/overlay?scale=2&token=REDACTED&bg=1"
        )

    def test_several(self) -> None:
        # The server reads the first. The others are hidden as well.
        self.assertEqual(
            redact_query(f"/scan?token={SECRET}&x=1&token={SECRET2}"),
            "/scan?token=REDACTED&x=1&token=REDACTED",
        )

    def test_encoded(self) -> None:
        cases = {
            # An encoded value is one value, whatever it decodes to.
            "/scan?token=a%2Bb%26c%3Dd": "/scan?token=REDACTED",
            "/scan?token=a+b": "/scan?token=REDACTED",
            "/scan?token=%E2%80%A6": "/scan?token=REDACTED",
            # An encoded name is still the name the server reads.
            "/scan?%74oken=" + SECRET: "/scan?%74oken=REDACTED",
            "/scan?tok%65n=" + SECRET: "/scan?tok%65n=REDACTED",
            # "=" inside the value: the value runs to the "&".
            f"/scan?token={SECRET}=x&y=1": "/scan?token=REDACTED&y=1",
        }
        for text, expected in cases.items():
            with self.subTest(text):
                self.assertEqual(redact_query(text), expected)

    def test_other_parameters_are_left_alone_whatever_their_case(self) -> None:
        self.assertEqual(
            redact_query(f"/scan?Token=a&TOKEN=b&tokens=c&my_token=d&token={SECRET}"),
            "/scan?Token=a&TOKEN=b&tokens=c&my_token=d&token=REDACTED",
        )

    def test_an_empty_value_has_nothing_to_hide(self) -> None:
        for text in ("/scan?token=", "/scan?token", "/scan?token=&x=1", "/scan?x=1&token="):
            with self.subTest(text):
                self.assertEqual(redact_query(text), text)

    def test_hides_exactly_what_the_server_reads_as_a_token(self) -> None:
        # Against yarl, which is what request.query is: after redaction the
        # server would find no token but REDACTED, and every other parameter as
        # it was.
        targets = [
            f"/scan?token={SECRET}",
            f"/scan?Token=a&token={SECRET}&token={SECRET2}&x=%26",
            f"/scan?%74oken={SECRET}&tok%65n={SECRET2}",
            f"/scan?a=1;token={SECRET}",  # ";" separates nothing
            f"/scan?to+ken={SECRET}&token=",
            f"/scan?token={SECRET}%&b=%zz",
            # White space is part of the query, before a token and inside one.
            *(f"/scan?x=a{space}&token={SECRET}" for space in WHITE_SPACE),
            f"/scan?token={SECRET}\u2028x&y=1",
        ]
        for target in targets:
            with self.subTest(target):
                before, after = URL(target).query, URL(redact_query(target)).query
                self.assertTrue(all(v in ("", REDACTED) for v in after.getall("token", [])))
                self.assertEqual(len(after.getall("token", [])), len(before.getall("token", [])))
                self.assertEqual(
                    [(k, v) for k, v in after.items() if k != "token"],
                    [(k, v) for k, v in before.items() if k != "token"],
                )

    def test_a_referer(self) -> None:
        self.assertEqual(
            redact_query(f"http://192.168.1.5:8787/overlay?scale=1.15&token={SECRET2}"),
            "http://192.168.1.5:8787/overlay?scale=1.15&token=REDACTED",
        )
        self.assertEqual(redact_query("http://192.168.1.5:8787/overlay"), "http://192.168.1.5:8787/overlay")
        self.assertEqual(
            redact_query(f"http://box/scan?token={SECRET}#top"), "http://box/scan?token=REDACTED#top"
        )

    def test_a_malformed_url_neither_raises_nor_leaks(self) -> None:
        cases = [
            f"http://[::1/scan?token={SECRET}",  # urllib.parse refuses this one
            f"not a url at all ?token={SECRET}",
            f"%zz?token={SECRET}&%%=1",
            f"http://box/scan?token={SECRET}é\x00",
            f"?token={SECRET}",
        ]
        for text in cases:
            with self.subTest(text):
                redacted = redact_query(text)
                self.assertNotIn(SECRET, redacted)
                self.assertIn("token=" + REDACTED, redacted)

    def test_white_space_does_not_end_the_query(self) -> None:
        # A Referer is one URL whatever it holds: browsers encode white space,
        # a hand-made client need not.
        for space in WHITE_SPACE:
            with self.subTest(repr(space)):
                self.assertEqual(
                    redact_query(f"http://box/scan?x=a{space}&token={SECRET}"),
                    f"http://box/scan?x=a{space}&token=REDACTED",
                )
                self.assertEqual(
                    redact_query(f"/api/state?x={space}&token={SECRET}&y=1"),
                    f"/api/state?x={space}&token=REDACTED&y=1",
                )
        self.assertEqual(redact_query(f"/scan?token={SECRET} {SECRET2}&x=1"), "/scan?token=REDACTED&x=1")

    def test_every_query_in_the_text(self) -> None:
        # The fragment's "?" starts another; the server reads neither as its
        # token here, and both are hidden.
        self.assertEqual(
            redact_query(f"http://box/scan?a=1#/x?token={SECRET}"), "http://box/scan?a=1#/x?token=REDACTED"
        )
        self.assertEqual(
            redact_query(f"http://box/scan?token={SECRET}#/x?token={SECRET2}"),
            "http://box/scan?token=REDACTED#/x?token=REDACTED",
        )


class RedactTextTests(unittest.TestCase):
    def test_a_url_quoted_in_a_message(self) -> None:
        # What a client error says about the URL it was given.
        redacted = redact_text(f"Cannot connect to url='http://box:8081/api/turn-report?token={SECRET}' now")
        self.assertNotIn(SECRET, redacted)
        self.assertTrue(redacted.endswith("token=REDACTED now"), redacted)

    def test_two_urls_in_a_message(self) -> None:
        self.assertEqual(
            redact_text(f"from http://a/x?token={SECRET} to http://b/y?q=1&token={SECRET2}"),
            "from http://a/x?token=REDACTED to http://b/y?q=1&token=REDACTED",
        )

    def test_what_aiohttp_quotes_of_a_request_it_refused(self) -> None:
        cases = {
            # The C parser's bytes repr of the request line, and of a header.
            f"b'GET /scan?token={SECRET}\\x01 HTTP/1.1'": "b'GET /scan?token=REDACTED HTTP/1.1'",
            f"b'Referer: http://box/scan?token={SECRET}\\x1f'": "b'Referer: http://box/scan?token=REDACTED",
            # A request line with white space in its target, as the parsers quote it.
            f"Bad status line 'GET /scan?x=a b&token={SECRET} HTTP/1.1'": (
                "Bad status line 'GET /scan?x=a b&token=REDACTED HTTP/1.1'"
            ),
            f"b'GET /api/state?x=\\xc2\\xa0&token={SECRET} HTTP/1.1'": (
                "b'GET /api/state?x=\\xc2\\xa0&token=REDACTED HTTP/1.1'"
            ),
            # A line over the limit, cut after 100 bytes, inside the token too.
            f"bytearray(b'/scan?token={SECRET}&pad=aaaa...').": (
                "bytearray(b'/scan?token=REDACTED&pad=aaaa...')."
            ),
            "bytearray(b'/scan?pad=aaaa&token=s3cr...').": "bytearray(b'/scan?pad=aaaa&token=REDACTED",
            # Any spelling the server reads as the name.
            f"b'GET /scan?%74oken={SECRET}&toke%6E={SECRET2}\\x01 HTTP/1.1'": (
                "b'GET /scan?%74oken=REDACTED&toke%6E=REDACTED HTTP/1.1'"
            ),
        }
        for text, expected in cases.items():
            with self.subTest(text):
                self.assertEqual(redact_text(text), expected)

    def test_nothing_else(self) -> None:
        for text in (
            "Error handling request from 127.0.0.1",
            "/scan?token=&x=1",
            "/scan?Token=a&mytoken=b&tokens=c",
            "token=a without a query",
            "",
        ):
            with self.subTest(text):
                self.assertEqual(redact_text(text), text)

    def test_never_less_than_redact_query_on_a_url_without_white_space(self) -> None:
        for target in (
            f"/scan?token={SECRET}",
            f"/scan?Token=a&token={SECRET}&token={SECRET2}&x=%26",
            f"/scan?%74oken={SECRET}&tok%65n={SECRET2}",
            f"/scan?token={SECRET}%&b=%zz",
            f"http://box/scan?a=1#/x?token={SECRET}",
            f"/scan?a=x?token={SECRET}",  # more: the server reads no token here
        ):
            with self.subTest(target):
                self.assertNotIn("s3cret", redact_text(target))


class HealthCheckTests(unittest.TestCase):
    def test_a_check_that_worked_is_quiet(self) -> None:
        for method in ("GET", "HEAD"):
            with self.subTest(method):
                self.assertTrue(is_quiet_health_check(method, "/healthz", 200))

    def test_everything_else_is_written(self) -> None:
        for method, path, status in [
            ("GET", "/healthz", 400),
            ("GET", "/healthz", 401),
            ("GET", "/healthz", 500),
            ("HEAD", "/healthz", 503),
            ("POST", "/healthz", 405),
            ("POST", "/healthz", 200),
            ("OPTIONS", "/healthz", 200),
            ("GET", "/healthz/", 200),
            ("GET", "/HEALTHZ", 200),
            ("GET", "/scan", 200),
            ("GET", "/overlay", 200),
        ]:
            with self.subTest(method=method, path=path, status=status):
                self.assertFalse(is_quiet_health_check(method, path, status))


def written(log_class, request, response, took: float = 3600.0) -> list[logging.LogRecord]:
    """The records one logger writes for one request that took ``took`` seconds.

    An hour by default: a WebSocket stays open that long, and the line gives
    the time it started.
    """
    logger = logging.getLogger("chat_cards.test.access")
    with mock.patch.object(logger, "handle") as handle:
        logger.setLevel(logging.INFO)
        log_class(logger, web.AccessLogger.LOG_FORMAT).log(request, response, took)
    return [call.args[0] for call in handle.call_args_list]


def both(request, response) -> tuple[logging.LogRecord, logging.LogRecord]:
    """Ours and aiohttp's own, for the same request."""
    (ours,), (theirs,) = written(AccessLogger, request, response), written(web.AccessLogger, request, response)
    return ours, theirs


def request_with(url: URL, headers=None):
    """A GET of ``url`` as a parser made it, where make_mocked_request would read a string."""
    return make_mocked_request("GET", "/", headers=headers or {}).clone(rel_url=url)


def request_for(target: str, **headers: str):
    transport = mock.Mock()
    transport.get_extra_info.return_value = ("192.0.2.7", 40000)
    return make_mocked_request(
        "GET", target, headers={"User-Agent": "OBS/31", **headers}, transport=transport
    )


class AccessLoggerTests(unittest.TestCase):
    def assertSameLine(self, ours: logging.LogRecord, theirs: logging.LogRecord) -> None:
        # Asked a moment apart, the two may be a second apart, and no more.
        ours_time, theirs_time = (
            datetime.datetime.strptime(r.request_start_time, "[%d/%b/%Y:%H:%M:%S %z]") for r in (ours, theirs)
        )
        self.assertLessEqual(abs((ours_time - theirs_time).total_seconds()), 1)
        # Everything else exactly, the offset after the clock included.
        for text in (lambda r: r.getMessage(), lambda r: r.request_start_time):
            self.assertEqual(CLOCK.sub("[T ", text(ours)), CLOCK.sub("[T ", text(theirs)))
        self.assertEqual(set(vars(ours)), set(vars(theirs)))  # the same extra fields
        fields = ("remote_address", "first_request_line", "response_status", "response_size", "request_header")
        for field in fields:
            self.assertEqual(getattr(ours, field), getattr(theirs, field), field)
        self.assertEqual((ours.levelno, ours.name), (theirs.levelno, theirs.name))

    def test_the_time_is_when_the_request_started_in_the_boxs_zone(self) -> None:
        # A zone with a half-hour offset. aiohttp keeps the offset it read for
        # up to half an hour, so it is made to read it again in this zone.
        reread = mock.patch.multiple(web.AccessLogger, _cached_tz=None, _cached_tz_expires=0.0)
        with local_zone("IST-5:30"), reread:
            ours, theirs = both(request_for("/overlay"), web.Response(status=200))
            an_hour_ago = datetime.datetime.now().astimezone() - datetime.timedelta(hours=1)
        self.assertSameLine(ours, theirs)
        self.assertTrue(ours.request_start_time.endswith(" +0530]"), ours.request_start_time)
        started = datetime.datetime.strptime(ours.request_start_time, "[%d/%b/%Y:%H:%M:%S %z]")
        self.assertLessEqual(abs((started - an_hour_ago).total_seconds()), 2)

    def test_an_http_10_request(self) -> None:
        request = make_mocked_request("GET", "/overlay?scale=2", headers={}, version=HttpVersion10)
        ours, theirs = both(request, web.Response(status=200))
        self.assertSameLine(ours, theirs)
        self.assertIn('"GET /overlay?scale=2 HTTP/1.0" 200', ours.getMessage())

    def test_the_line_is_aiohttps_own_when_there_is_nothing_to_hide(self) -> None:
        request = request_for("/overlay?scale=1.15", Referer="http://192.168.1.5:8787/scan")
        ours, theirs = both(request, web.Response(status=200, text="page"))
        self.assertSameLine(ours, theirs)
        self.assertIn('"GET /overlay?scale=1.15 HTTP/1.1" 200', ours.getMessage())

    def test_without_a_referer_or_a_user_agent(self) -> None:
        request = make_mocked_request("POST", "/api/pack", headers={})
        ours, theirs = both(request, web.Response(status=201))
        self.assertSameLine(ours, theirs)
        self.assertTrue(ours.getMessage().endswith('"-" "-"'))

    def test_the_tokens_and_nothing_else_are_hidden(self) -> None:
        request = request_for(
            f"/scan?token={SECRET}&x=1", Referer=f"http://192.168.1.5:8787/overlay?token={SECRET2}"
        )
        ours, theirs = both(request, web.Response(status=200))
        self.assertIn(SECRET, theirs.getMessage())  # what aiohttp's own would have written

        self.assertNotIn("s3cret", repr(ours.__dict__))
        self.assertIn('"GET /scan?token=REDACTED&x=1 HTTP/1.1"', ours.getMessage())
        self.assertIn('"http://192.168.1.5:8787/overlay?token=REDACTED"', ours.getMessage())
        self.assertEqual(
            CLOCK.sub("[T ", ours.getMessage()),
            CLOCK.sub("[T ", theirs.getMessage().replace(SECRET2, REDACTED).replace(SECRET, REDACTED)),
        )

    def test_white_space_a_header_can_hold(self) -> None:
        # What test_white_space_in_a_referer feeds the logger, and no more.
        for parser in PARSERS:
            for space in WHITE_SPACE:
                with self.subTest(parser=parser.__module__, space=repr(space)):
                    referer = f"http://box/scan?x=a{space}&token=S"
                    raw = raw_request(b"/overlay", b"Referer: " + referer.encode())
                    if space in HEADER_WHITE_SPACE:
                        self.assertEqual(parsed(raw, parser).headers["Referer"], referer)
                    else:
                        with self.assertRaises(HttpProcessingError):
                            parsed(raw, parser)

    def test_white_space_in_a_referer(self) -> None:
        for space in HEADER_WHITE_SPACE:
            with self.subTest(repr(space)):
                referer = f"http://192.168.1.5:8787/scan?x=a{space}&token={SECRET2}"
                ours, theirs = both(request_for("/overlay", Referer=referer), web.Response(status=200))
                self.assertNotIn("s3cret", repr(ours.__dict__))
                self.assertEqual(
                    CLOCK.sub("[T ", ours.getMessage()),
                    CLOCK.sub("[T ", theirs.getMessage().replace(SECRET2, REDACTED)),
                )

    def test_white_space_in_a_target_the_pure_python_parser_lets_through(self) -> None:
        # aiohttp without its C extension splits the request line at spaces
        # alone, so other white space reaches the target, and the server reads
        # the token after it.
        for space in WHITE_SPACE[1:]:
            with self.subTest(repr(space)):
                message = parsed(raw_request(f"/api/state?x={space}&token={SECRET}".encode()))
                request = request_with(message.url, message.headers)
                self.assertEqual(request.query["token"], SECRET)
                ours, theirs = both(request, web.Response(status=200))
                self.assertIn(SECRET, theirs.getMessage())
                self.assertNotIn("s3cret", repr(ours.__dict__))
                self.assertIn(f'"GET /api/state?x={space}&token=REDACTED HTTP/1.1"', ours.getMessage())

    def test_the_query_the_server_reads(self) -> None:
        # aiohttp 3.13's C parser looks for the "#" that ends a query from the
        # character after the first one, so ?#&token= gives the server the
        # token. The URL that parser makes of such a target, on any aiohttp:
        url = URL.build(path="/api/state", query_string=f"#&token={SECRET}", encoded=True)
        request = request_with(url)
        self.assertEqual(request.query["token"], SECRET)
        ours, theirs = both(request, web.Response(status=200))
        self.assertIn(f'"GET /api/state?#&token={SECRET} HTTP/1.1"', theirs.getMessage())
        self.assertNotIn("s3cret", repr(ours.__dict__))
        self.assertTrue(same_text(ours.getMessage(), theirs.getMessage().replace(SECRET, REDACTED)))
        # A "?token=" in the fragment is hidden as well, as redact_query hides it.
        url = URL.build(path="/scan", query_string="a=1", fragment=f"/x?token={SECRET2}", encoded=True)
        (ours,) = written(AccessLogger, request_with(url), web.Response(status=200))
        self.assertIn('"GET /scan?a=1#/x?token=REDACTED HTTP/1.1"', ours.getMessage())

    def test_the_query_each_parser_hands_over(self) -> None:
        # Through the parsers themselves: the line hides what request.query
        # reads as a token, and a token in what the parser made the fragment,
        # which the server does not read, is written as it came.
        targets = [
            f"/api/state?#&token={SECRET}",
            f"/api/state?#x#&token={SECRET}",
            f"/api/state?x=1#&token={SECRET}",
            f"/api/state?token={SECRET}#&token={SECRET2}",
            f"//api/state?#&token={SECRET}",
        ]
        for parser in PARSERS:
            for target in targets:
                with self.subTest(parser=parser.__module__, target=target):
                    message = parsed(raw_request(target.encode()), parser)
                    request = request_with(message.url, message.headers)
                    read = request.query.getall("token", [])
                    ours, theirs = both(request, web.Response(status=200))
                    expected = theirs.getMessage()
                    for value in read:
                        expected = expected.replace(value, REDACTED)
                        self.assertNotIn(value, repr(ours.__dict__))
                    self.assertTrue(same_text(ours.getMessage(), expected), (ours.getMessage(), expected))

    def test_no_line_for_a_health_check_that_worked(self) -> None:
        for method in ("GET", "HEAD"):
            with self.subTest(method):
                request = make_mocked_request(method, "/healthz")
                self.assertEqual(written(AccessLogger, request, web.Response(status=200)), [])
        # A query does not make it another path.
        request = make_mocked_request("GET", "/healthz?x=1")
        self.assertEqual(written(AccessLogger, request, web.Response(status=200)), [])
        failed = written(AccessLogger, make_mocked_request("GET", "/healthz"), web.Response(status=500))
        self.assertEqual(len(failed), 1)

    def test_a_line_it_cannot_write_does_not_fail_the_request(self) -> None:
        broken = mock.Mock(method="GET", path="/scan", version=None)  # no .major: the line fails
        logger = logging.getLogger("chat_cards.test.access")
        with self.assertLogs(logger, level="ERROR") as logs:
            AccessLogger(logger, web.AccessLogger.LOG_FORMAT).log(broken, web.Response(status=200), 0.1)
        self.assertEqual(logs.records[0].getMessage(), "Error in logging")

    def test_enabled_follows_the_logger(self) -> None:
        logger = logging.getLogger("chat_cards.test.access.enabled")
        logger.setLevel(logging.WARNING)
        self.assertFalse(AccessLogger(logger, web.AccessLogger.LOG_FORMAT).enabled)
        logger.setLevel(logging.INFO)
        self.assertTrue(AccessLogger(logger, web.AccessLogger.LOG_FORMAT).enabled)


class Breakable(MockCardSightClient):
    """The mock client, until told to fail the one thing /healthz asks of it."""

    broken = False

    @property
    def configured(self) -> bool:
        if self.broken:
            raise RuntimeError("the health check broke")
        return True


class RealAppTests(unittest.TestCase):
    def test_what_the_app_writes_on_loopback(self) -> None:
        async def run() -> list[logging.LogRecord]:
            config = Config(
                state_dir=pathlib.Path(tempfile.mkdtemp()),
                mock=True,
                token=SECRET,
                # multichat takes its own token in the query too; the start names this URL.
                report_url=f"http://127.0.0.1:{free_port()}/api/turn-report?token=s3cret-three",
            )
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", web.NotAppKeyWarning)
                app = server.create_app(config)
                app["client"] = client = Breakable()
            # What run_app builds from __main__'s arguments; the logger stays
            # aiohttp.access, the default.
            runner = web.AppRunner(app, access_log_class=AccessLogger)
            with self.assertLogs(level="DEBUG") as captured:  # every logger, everything
                await runner.setup()
                try:
                    await web.TCPSite(runner, "127.0.0.1", 0).start()
                    base = "http://127.0.0.1:%d" % runner.addresses[0][1]
                    await until(lambda: app["health"]["checks"] == "done")
                    async with aiohttp.ClientSession() as http:

                        async def status(method: str, path: str, **headers: str) -> int:
                            async with http.request(method, base + path, headers=headers) as response:
                                await response.read()
                                return response.status

                        self.assertEqual(await status("GET", "/healthz"), 200)
                        self.assertEqual(await status("GET", "/healthz?x=1"), 200)
                        self.assertEqual(await status("HEAD", "/healthz"), 200)
                        self.assertEqual(await status("POST", "/healthz"), 405)
                        self.assertEqual(
                            await status(
                                "GET",
                                f"/scan?token={SECRET}",
                                Referer=f"{base}/overlay?scale=1.15&token={SECRET2}",
                            ),
                            200,
                        )
                        # A wrong guess is hidden too: the right one may be a typo away.
                        self.assertEqual(await status("GET", "/overlay?token=s3cret-on"), 401)
                        client.broken = True
                        self.assertEqual(await status("GET", "/healthz"), 500)

                    def lines() -> list[logging.LogRecord]:
                        return [r for r in captured.records if r.name == "aiohttp.access"]

                    await until(lambda: len(lines()) >= 4)
                    await asyncio.sleep(0.1)  # and no more come
                finally:
                    await runner.cleanup()

            self.assertIn(
                "Reporting pack summaries to http://127.0.0.1:%d/api/turn-report?token=REDACTED"
                % URL(config.report_url).port,
                [r.getMessage() for r in captured.records],
            )
            for record in captured.records:
                self.assertNotIn("s3cret", repr(record.__dict__))
            self.assertNotIn("s3cret", "\n".join(captured.output))
            return lines()

        access = asyncio.run(run())
        requests = [re.search(r'"(\w+) (\S+) HTTP/1\.1" (\d+)', r.getMessage()).groups() for r in access]
        self.assertEqual(
            requests,
            [
                ("POST", "/healthz", "405"),
                ("GET", "/scan?token=REDACTED", "200"),
                ("GET", "/overlay?token=REDACTED", "401"),
                ("GET", "/healthz", "500"),
            ],
        )
        self.assertIn('/overlay?scale=1.15&token=REDACTED"', access[1].getMessage())
        self.assertTrue(all(r.levelno == logging.INFO for r in access))


# Requests aiohttp's C parser refuses with a 400, each with the token in the
# part it quotes. The pure-Python parser takes whole lines, and refuses the
# first six.
_S = SECRET.encode()
REFUSED = {
    "a space in the target": raw_request(b"/scan?x=a b&token=" + _S),
    "white space before the value": raw_request(b"/scan?token= " + _S),
    "a target over 8190 bytes": raw_request(b"/scan?token=" + _S + b"&pad=" + b"a" * 9000),
    "a Referer over 8190 bytes": raw_request(
        b"/scan", b"Referer: http://box/scan?token=" + _S + b"&pad=" + b"a" * 9000
    ),
    "a control character in the Referer": raw_request(
        b"/scan", b"Referer: http://box/scan?token=" + _S + b"\x1f"
    ),
    # The C parser quotes what came in the read that failed, here without the
    # "token=" that marks the value.
    "a Referer in two reads": in_two(
        raw_request(b"/scan", b"Referer: http://box/scan?token=" + _S + b"\x1f"), _S
    ),
    "a control character in the target": raw_request(b"/scan?token=" + _S + b"\x01"),
    "the token's name in an earlier read": in_two(raw_request(b"/scan?token=" + _S + b"\x01"), b"en="),
    "the value in a read of its own": in_two(raw_request(b"/scan?token=" + _S + b"\x01"), _S),
    "a raw non-breaking space in the target": raw_request(b"/scan?x=\xc2\xa0&token=" + _S),
    "non-ASCII in the target": raw_request(b"/scan?token=" + _S + b"\xc3\xa9"),
    "an unknown HTTP version": raw_request(b"/scan?token=" + _S, version=b"HTTP/9.9"),
}
PARSER_ERROR = re.compile(r"aiohttp\.http_exceptions\.\w+: 400")


class TokenFilterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.logger = logging.getLogger("chat_cards.test.server")
        self.logger.setLevel(logging.DEBUG)
        self.filter = TokenFilter()
        self.logger.addFilter(self.filter)
        self.addCleanup(self.logger.removeFilter, self.filter)

    def test_what_aiohttp_writes_about_a_request_it_refused(self) -> None:
        for parser in PARSERS:
            refused = 0
            for name, raw in REFUSED.items():
                try:
                    parsed(raw, parser)
                except Exception as exc:
                    error = exc
                else:
                    continue  # this parser takes it
                refused += 1
                with self.subTest(parser=parser.__module__, request=name):
                    self.assertIn("s3cret", str(error))
                    with self.assertLogs(self.logger, level="DEBUG") as logs:
                        self.logger.exception("Error handling request from %s", "127.0.0.1", exc_info=error)
                    (record,) = logs.records
                    self.assertNotIn("s3cret", logs.output[0])
                    self.assertNotIn("s3cret", repr(record.__dict__))
                    self.assertIsNone(record.exc_info)  # the raw bytes go with it
                    self.assertEqual(record.getMessage(), "Error handling request from 127.0.0.1")
                    # Its class and its status, and nothing it quotes.
                    self.assertEqual(record.exc_text, f"aiohttp.http_exceptions.{type(error).__name__}: 400")
                    self.assertTrue(logs.output[0].endswith("\n" + record.exc_text))
            self.assertGreaterEqual(refused, 6 if parser is HttpRequestParserPy else len(REFUSED))

    def test_an_exception_raised_from_a_parser_error(self) -> None:
        raw = raw_request(b"/scan?token= " + _S)
        for how in ("cause", "context"):
            with self.subTest(how):
                try:
                    try:
                        parsed(raw)
                    except HttpProcessingError as error:
                        if how == "cause":
                            raise RuntimeError(f"could not read {error.message}") from error
                        raise RuntimeError(f"could not read {error.message}")
                except RuntimeError as exc:
                    outer = exc
                with self.assertLogs(self.logger, level="ERROR") as logs:
                    self.logger.error("Unhandled exception", exc_info=outer)
                (record,) = logs.records
                self.assertNotIn("s3cret", logs.output[0])
                self.assertIsNone(record.exc_info)
                self.assertEqual(record.exc_text, "RuntimeError\naiohttp.http_exceptions.BadStatusLine: 400")

    def test_the_message_and_its_arguments(self) -> None:
        with self.assertLogs(self.logger, level="DEBUG") as logs:
            self.logger.debug("Bad status line %r", f"GET /scan?x=a b&token={SECRET} HTTP/1.1")
        self.assertEqual(
            logs.records[0].getMessage(), "Bad status line 'GET /scan?x=a b&token=REDACTED HTTP/1.1'"
        )
        self.assertEqual(logs.records[0].args, ())

    def test_any_other_traceback(self) -> None:
        # What asyncio writes about aiohttp's request handler when a CONNECT
        # target is no host and port: a traceback that quotes it.
        try:
            URL.build(authority=f"127.0.0.1:443?token={SECRET}", encoded=True).host
        except ValueError as exc:
            error = exc
        with self.assertLogs(self.logger, level="ERROR") as logs:
            self.logger.error("Task exception was never retrieved", exc_info=error)
        (record,) = logs.records
        self.assertNotIn("s3cret", logs.output[0])
        self.assertIsNone(record.exc_info)
        self.assertIn("Traceback", record.exc_text)
        self.assertIn("token=REDACTED", record.exc_text)

    def test_a_record_with_nothing_to_hide_is_left_as_it_was(self) -> None:
        error = ValueError("no token here")
        with self.assertLogs(self.logger, level="ERROR") as logs:
            self.logger.error("Unhandled %s", "exception", exc_info=error)
        (record,) = logs.records
        self.assertEqual((record.msg, record.args), ("Unhandled %s", ("exception",)))
        self.assertIs(record.exc_info[1], error)

    def test_a_record_it_cannot_read_is_not_passed_on(self) -> None:
        error = ValueError(f"/scan?token={SECRET}")
        with self.assertLogs(self.logger, level="ERROR") as logs:
            self.logger.error("%s %s", f"/scan?token={SECRET}", exc_info=error)  # one argument short
        (record,) = logs.records
        self.assertNotIn("s3cret", repr(record.__dict__))
        self.assertEqual(record.getMessage(), "A log line that could not be checked for tokens was left out")
        self.assertIsNone(record.exc_info)
        self.assertIsNone(record.exc_text)
        self.assertNotIn("s3cret", logs.output[0])
        self.assertNotIn("Traceback", logs.output[0])

    def test_on_the_real_app(self) -> None:
        async def run() -> tuple[list[logging.LogRecord], list[str]]:
            config = Config(state_dir=pathlib.Path(tempfile.mkdtemp()), mock=True, token=SECRET)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", web.NotAppKeyWarning)
                app = server.create_app(config)
            for name in FILTERED_LOGGERS:
                logging.getLogger(name).addFilter(self.filter)
                self.addCleanup(logging.getLogger(name).removeFilter, self.filter)
            runner = web.AppRunner(app, access_log_class=AccessLogger)
            with self.assertLogs(level="DEBUG") as captured:  # every logger, everything
                await runner.setup()
                try:
                    await web.TCPSite(runner, "127.0.0.1", 0).start()
                    port = runner.addresses[0][1]

                    async def send(*reads: bytes, answered: bool = True) -> None:
                        reader, writer = await asyncio.open_connection("127.0.0.1", port)
                        writer.get_extra_info("socket").setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        for index, read in enumerate(reads):
                            if index:
                                await asyncio.sleep(0.05)  # so that the server reads it on its own
                            writer.write(read)
                            await writer.drain()
                        if answered:
                            await reader.read()
                        writer.close()
                        await writer.wait_closed()

                    for raw in REFUSED.values():
                        await send(*(raw if isinstance(raw, tuple) else (raw,)))

                    def records(name: str) -> list[logging.LogRecord]:
                        return [r for r in captured.records if r.name == name]

                    await until(lambda: len(records("aiohttp.access")) >= len(REFUSED))
                    # A protocol the server does not offer: aiohttp's WebSocket warning quotes it.
                    key = base64.b64encode(os.urandom(16))
                    await send(
                        raw_request(
                            b"/ws?token=" + _S,
                            b"Upgrade: websocket",
                            b"Sec-WebSocket-Key: " + key,
                            b"Sec-WebSocket-Version: 13",
                            b"Sec-WebSocket-Protocol: chat?token=" + _S,
                        ).replace(b"Connection: close", b"Connection: Upgrade"),
                        answered=False,
                    )
                    await until(lambda: records("aiohttp.websocket"))
                    # A CONNECT target that is no host and port fails aiohttp's
                    # request handler, and asyncio reports the task once it is
                    # gone. (aiohttp 3.14 refuses one without a Host header
                    # before that, as a parser error.)
                    connect = b"CONNECT 127.0.0.1:443?token=" + _S + b" HTTP/1.1\r\nHost: box\r\n\r\n"
                    await send(connect, answered=False)

                    def task_reported() -> bool:
                        gc.collect()  # asyncio reports a failed task when it is collected
                        return bool(connect_reports(records("asyncio")))

                    await until(task_reported)
                finally:
                    await runner.cleanup()
            return captured.records, captured.output

        records, output = asyncio.run(run())
        self.assertNotIn("s3cret", "\n".join(output))
        for record in records:
            self.assertNotIn("s3cret", repr(record.__dict__))
        # Either parser refuses the first six, and aiohttp says so naming the
        # error and its status alone.
        refusals = [r for r in records if r.name == SERVER_LOGGER and r.levelno == logging.ERROR]
        self.assertGreaterEqual(len(refusals), 6)
        for record in refusals:
            self.assertEqual(record.getMessage(), "Error handling request from 127.0.0.1")
            self.assertRegex(record.exc_text, PARSER_ERROR)
        (warning,) = [r for r in records if r.name == "aiohttp.websocket"]
        self.assertIn("chat?token=REDACTED", warning.getMessage())
        (failed,) = connect_reports([r for r in records if r.name == "asyncio"])
        self.assertEqual(failed.levelno, logging.ERROR)
        self.assertIn("443?token=REDACTED", failed.exc_text)


def connect_reports(records: list[logging.LogRecord]) -> list[logging.LogRecord]:
    """The records whose traceback quotes the CONNECT target of TokenFilterTests."""
    return [r for r in records if "443?token=" in (r.exc_text or "")]


class EntryPointTests(unittest.TestCase):
    def setUp(self) -> None:
        # main() puts its filter on loggers that outlive the test.
        for name in FILTERED_LOGGERS:
            logger = logging.getLogger(name)
            self.addCleanup(setattr, logger, "filters", list(logger.filters))

    def test_run_app_is_given_the_logger(self) -> None:
        config = Config(state_dir=pathlib.Path(tempfile.mkdtemp()), mock=True)
        with mock.patch.object(entry, "config_from_args", return_value=config), \
                mock.patch.object(entry.logging, "basicConfig"), \
                mock.patch.object(entry.web, "run_app") as run_app, \
                warnings.catch_warnings():
            warnings.simplefilter("ignore", web.NotAppKeyWarning)
            with self.assertLogs("chat_cards", level="INFO"):
                entry.main()
        kwargs = run_app.call_args.kwargs
        self.assertIs(kwargs["access_log_class"], AccessLogger)
        # Its logger is aiohttp's default, aiohttp.access: neither replaced nor turned off.
        self.assertNotIn("access_log", kwargs)
        self.assertNotIn("access_log_format", kwargs)

    def test_the_filter_is_in_place_when_the_server_starts(self) -> None:
        loggers = [logging.getLogger(name) for name in FILTERED_LOGGERS]
        before = {logger.name: list(logger.filters) for logger in loggers}
        # run_app serves until the service stops: what counts is what is in
        # place when it is called.
        when_called: dict[str, list[logging.Filter]] = {}

        def run_app(*args, **kwargs) -> None:
            when_called.update({logger.name: list(logger.filters) for logger in loggers})

        config = Config(state_dir=pathlib.Path(tempfile.mkdtemp()), mock=True)
        with mock.patch.object(entry, "config_from_args", return_value=config), \
                mock.patch.object(entry.logging, "basicConfig"), \
                mock.patch.object(entry.web, "run_app", side_effect=run_app), \
                warnings.catch_warnings():
            warnings.simplefilter("ignore", web.NotAppKeyWarning)
            with self.assertLogs("chat_cards", level="INFO"):
                entry.main()
        self.assertEqual(sorted(when_called), sorted(FILTERED_LOGGERS))
        for name, filters in when_called.items():
            with self.subTest(name):
                added = [f for f in filters if f not in before[name]]
                self.assertEqual([type(f) for f in added], [TokenFilter])


if __name__ == "__main__":
    unittest.main()
