"""The access log: aiohttp's line for each request, less health checks and tokens.

aiohttp writes one line per request to the logger ``aiohttp.access``, in the
format ``%a %t "%r" %s %b "%{Referer}i" "%{User-Agent}i"``. ``AccessLogger``
writes the same line, field for field and to the same logger, with two
differences.

A health check that succeeded writes no line. mailroom asks ``/healthz`` every
15 s, and its dashboard shows the newest 200 lines of a plugin's log: a line for
each check pushed the lines of the start out of that view within the hour. A
check that failed, and any other method on ``/healthz``, is written as before.

The value of every ``token`` query parameter is written as ``REDACTED``, in the
request line and in the Referer. The scanner and the overlay take the access
token as ``?token=``, and the asset and API requests a page opened that way
makes send its address, token and all, as their Referer. Its WebSocket request
sends no Referer and carries the token in its own URL.

Three other loggers write text a client sent. aiohttp writes about a request it
refuses as malformed to ``aiohttp.server``: an error whose message quotes the
raw request line or header. Its WebSocket warnings, on ``aiohttp.websocket``,
quote the protocols a client asked for. asyncio reports a task that failed,
such as aiohttp's request handler on a CONNECT target it cannot read.
``TokenFilter`` is on all three (``FILTERED_LOGGERS``).

``__main__`` hands the class to ``web.run_app`` as ``access_log_class`` and puts
the filter on those loggers before the server starts.
"""

from __future__ import annotations

import datetime
import logging
import re
from collections.abc import Iterator
from urllib.parse import unquote_plus

from aiohttp.abc import AbstractAccessLogger
from aiohttp.http_exceptions import HttpProcessingError
from aiohttp.web import BaseRequest, StreamResponse

# What a hidden value is written as. Plain ASCII, so that the request line in
# the log is still a well-formed URL for whatever reads it.
REDACTED = "REDACTED"

TOKEN_PARAMETER = "token"
HEALTH_PATH = "/healthz"
SERVER_LOGGER = "aiohttp.server"
# The loggers TokenFilter is on: what aiohttp writes about a request it
# refused, its WebSocket warnings, and asyncio's report of a task that failed.
FILTERED_LOGGERS = (SERVER_LOGGER, "aiohttp.websocket", "asyncio")

# A query in one URL: what follows a "?", up to a "#", as yarl reads a URL. A
# Referer is one URL, and white space in one is part of its query. The access
# line takes a request's own query from the request (_shown_target).
_QUERY = re.compile(r"\?([^#]*)")


def _spelled(name: str) -> str:
    """A pattern for ``name`` with any of its characters percent-encoded."""
    return "".join(f"(?:{re.escape(char)}|%(?i:{ord(char):02x}))" for char in name)


# A token in other text, where a URL ends at white space: a "token=" in any
# spelling that decodes to it, after a "?" or a "&". Its value runs to the next
# "&", "#" or white space. A "&" anywhere counts, so that a token after white
# space in a quoted URL is found too.
_TOKEN_IN_TEXT = re.compile(rf"(?<=[?&])({_spelled(TOKEN_PARAMETER)})=[^&#\s]+")


def _redact_pairs(query: str) -> str:
    pairs = query.split("&")
    for index, pair in enumerate(pairs):
        key, equals, value = pair.partition("=")
        if equals and value and unquote_plus(key) == TOKEN_PARAMETER:
            pairs[index] = f"{key}={REDACTED}"
    return "&".join(pairs)


def redact_query(url: str) -> str:
    """``url`` with the value of every ``token`` query parameter written as REDACTED.

    ``url`` is one URL: a Referer, a configured address. Its query runs from
    the "?" to a "#", white space included, as yarl reads it. A parameter is
    found the way yarl reads a query: the query is split at "&" only, and a
    name counts once it is decoded, so ``%74oken`` is a token and ``Token`` is
    not. Every occurrence is replaced, not only the first one, which is the one
    the server reads, and so is one after a "?" in the fragment. An empty value
    stays empty: there is nothing in it to hide.

    Never raises. A Referer is whatever the client sent, URL or not.
    """
    if "?" not in url:
        return url
    return _QUERY.sub(lambda match: "?" + _redact_pairs(match.group(1)), url)


def redact_text(text: str) -> str:
    """``text`` with the value of every ``token`` parameter in it written as REDACTED.

    For text that quotes URLs, such as an exception's message or a traceback,
    where a URL ends at white space. Every ``token=`` after a "?" or a "&" is a
    token, with the name in any spelling that decodes to it, and its value runs
    to the next "&", "#" or white space. That finds more than ``redact_query``
    does on one URL, and never less, except in a value with white space in it:
    the part after the white space is left. A quote or a bracket that closes a
    value in a repr goes with the value, because a token may hold one.
    """
    return _TOKEN_IN_TEXT.sub(lambda match: f"{match.group(1)}={REDACTED}", text)


def _shown_target(request: BaseRequest) -> str:
    """``request.path_qs``, the target in aiohttp's line, with every token hidden.

    The query is the text ``request.query`` is parsed from,
    ``request.rel_url.raw_query_string``, wherever the parser ended it. aiohttp
    3.13's C parser looks for the "#" that ends a query from the character
    after the first one, so a "#" right after the "?" is part of the query
    there, and ``?#&token=T`` gives the server the token T. ``path_qs`` is
    that URL written out, so it ends with "?", the query, and "#" and the
    fragment when there is one. The fragment goes through ``redact_query``. A
    target without a query has nothing the server reads as a token, and goes
    through ``redact_query`` whole.
    """
    target = request.path_qs
    url = request.rel_url
    query = url.raw_query_string
    fragment = f"#{url.raw_fragment}" if url.raw_fragment else ""
    if query and target.endswith(f"?{query}{fragment}"):
        start = len(target) - len(fragment) - len(query)
        return target[:start] + _redact_pairs(query) + redact_query(fragment)
    return redact_query(target)


def is_quiet_health_check(method: str, path: str, status: int) -> bool:
    """True for a request the access log leaves out: a health check that worked."""
    return method in ("GET", "HEAD") and path == HEALTH_PATH and status < 400


class AccessLogger(AbstractAccessLogger):
    """aiohttp's default access-log line, without successful health checks or tokens.

    It writes aiohttp's default format whatever ``log_format`` it is given;
    ``web.run_app`` is never given another one here. The record carries the
    same ``extra`` fields as aiohttp's own, with the same values redacted, for a
    handler that writes them out. tests/test_accesslog.py compares both with
    aiohttp's AccessLogger, so a change to aiohttp's default fails a test
    rather than going unnoticed.
    """

    def log(self, request: BaseRequest, response: StreamResponse, time: float) -> None:
        try:
            if is_quiet_health_check(request.method, request.path, response.status):
                return
            remote = "-" if request.remote is None else request.remote
            start = datetime.datetime.now().astimezone() - datetime.timedelta(seconds=time)
            started = start.strftime("[%d/%b/%Y:%H:%M:%S %z]")
            version = request.version
            line = f"{request.method} {_shown_target(request)} HTTP/{version.major}.{version.minor}"
            referer = redact_query(request.headers.get("Referer", "-"))
            agent = request.headers.get("User-Agent", "-")
            status, size = response.status, response.body_length
            self.logger.info(
                f'{remote} {started} "{line}" {status} {size} "{referer}" "{agent}"',
                extra={
                    "remote_address": remote,
                    "request_start_time": started,
                    "first_request_line": line,
                    "response_status": status,
                    "response_size": size,
                    "request_header": {"Referer": referer, "User-Agent": agent},
                },
            )
        except Exception:
            # As aiohttp's own logger does: a line that cannot be written must
            # not fail the request it is about.
            self.logger.exception("Error in logging")

    @property
    def enabled(self) -> bool:
        # aiohttp asks once per connection, and formats nothing when this is
        # false, as for its own logger.
        return self.logger.isEnabledFor(logging.INFO)


class TokenFilter(logging.Filter):
    """Hides tokens in what the loggers in ``FILTERED_LOGGERS`` write.

    aiohttp reports a request it refused as malformed, such as one with a
    control character or white space in its target or with a line or a header
    over 8190 bytes, on ``aiohttp.server``: "Error handling request" with the
    parser's exception, while the access line for the same request is
    ``"UNKNOWN / HTTP/1.0" 400``. That exception's message quotes the raw
    request line or header, as a bytes repr or cut after its first 100 bytes,
    and the C parser quotes only what arrived in the read that failed. The
    "token=" that marks a value may have come in an earlier read, and white
    space before or inside a value ends a match too soon, so no search of that
    text finds every token in it. An exception from aiohttp's HTTP parser
    (``HttpProcessingError``), or one raised from it, is therefore written as
    the class of each exception in its chain with the parser's status code,
    for example ``aiohttp.http_exceptions.InvalidURLError: 400``, and with no
    message.

    Any other message and traceback go through ``redact_text``. When that hides
    something, the record keeps the redacted text and loses the exception
    itself, which still holds the raw text, so that no handler can format it
    again. A record this cannot read is replaced by a notice, never passed on
    as it was.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
            hidden = redact_text(message)
            if hidden != message:
                record.msg, record.args = hidden, ()
            if record.exc_info:
                chain = list(_chain(record.exc_info[1]))
                if any(isinstance(error, HttpProcessingError) for error in chain):
                    record.exc_info, record.exc_text = None, _classes(chain)
                else:
                    text = record.exc_text or _FORMATTER.formatException(record.exc_info)
                    hidden = redact_text(text)
                    if hidden != text:
                        record.exc_info, record.exc_text = None, hidden
        except Exception:
            record.msg, record.args = "A log line that could not be checked for tokens was left out", ()
            record.exc_info = record.exc_text = None
        return True


def _chain(error: object) -> Iterator[BaseException]:
    """``error`` and each exception a traceback of it shows: its cause, or its context."""
    seen: set[int] = set()
    while isinstance(error, BaseException) and id(error) not in seen:
        seen.add(id(error))
        yield error
        if error.__cause__ is not None:
            error = error.__cause__
        elif error.__suppress_context__:
            error = None
        else:
            error = error.__context__


def _classes(chain: list[BaseException]) -> str:
    """A line per exception: its class as a traceback names it, and a parser error's status code."""
    lines = []
    for error in chain:
        kind = type(error)
        name = kind.__qualname__
        if kind.__module__ not in ("builtins", "__main__"):
            name = f"{kind.__module__}.{name}"
        lines.append(f"{name}: {error.code}" if isinstance(error, HttpProcessingError) else name)
    return "\n".join(lines)


# Formats a traceback the way logging's default formatter does.
_FORMATTER = logging.Formatter()
