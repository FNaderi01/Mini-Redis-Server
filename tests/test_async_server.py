"""Tests for async_server.py and the MiniRESP limits it relies on.

Network tests run the asyncio server in a background thread with its own event
loop, and talk to it with the blocking Client from test_server.py.
"""
import asyncio
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from async_server import Limits, process_one_command, start_server
from main import MiniRedis
from resp import IncompleteRequest, MiniRESP, ProtocolError
from tests.test_server import HOST, PARTIAL_GET, PING, PONG, Client, bulk, encode

MiB = 1024 * 1024


# --------------------------------------------------------------------------
# Fixture
# --------------------------------------------------------------------------

async def _shutdown(server: asyncio.Server) -> None:
    server.close()
    if hasattr(server, "abort_clients"):          # Python 3.13+
        server.abort_clients()
    tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    try:
        await asyncio.wait_for(server.wait_closed(), timeout=2)
    except asyncio.TimeoutError:
        pass


@pytest.fixture
def async_server():
    """Factory: async_server(limits) starts a server and returns its port."""
    running = []

    def start(limits: Limits = Limits()) -> int:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind((HOST, 0))
        sock.listen()
        port = sock.getsockname()[1]
        loop = asyncio.new_event_loop()
        ready = threading.Event()

        def run():
            asyncio.set_event_loop(loop)
            server = loop.run_until_complete(start_server(limits=limits, sock=sock))
            ready.set()
            loop.run_forever()
            loop.run_until_complete(_shutdown(server))
            loop.close()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        assert ready.wait(5), "server did not start"
        running.append((loop, thread))
        return port

    yield start
    for loop, thread in running:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)


def expect_error_then_close(c: Client, contains: bytes) -> None:
    error = c.read_reply()
    assert error.startswith(b"-ERR "), error
    assert contains in error, error
    c.assert_closed_by_server()


# --------------------------------------------------------------------------
# 1. MiniRESP limits (unit)
# --------------------------------------------------------------------------

LIMITED = dict(max_bulk_len=MiB, max_array_len=1024, max_header_len=64)

@pytest.mark.parametrize("data, message", [
    (b"*1025\r\n", "Array length 1025 exceeds"),
    (b"*1\r\n$1048577\r\n", "Bulk string length 1048577 exceeds"),
    (b"*" + b"1" * 70, "header exceeds 64 bytes"),               # no CRLF yet: rejected early
    (b"*1\r\n$" + b"1" * 70, "header exceeds 64 bytes"),
    (b"*" + b"1" * 65 + b"\r\n", "header exceeds 64 bytes"),     # CRLF present but line too long
], ids=["array", "bulk", "array-header-no-crlf", "bulk-header-no-crlf", "header-with-crlf"])
def test_resp_limit_violations_raise_protocol_error(data, message):
    with pytest.raises(ProtocolError, match=message):
        MiniRESP(**LIMITED).parser(data)


def test_resp_bulk_limit_rejects_before_payload_arrives():
    # only the header is present; without the limit this would be IncompleteRequest
    with pytest.raises(ProtocolError):
        MiniRESP(**LIMITED).parser(b"*1\r\n$999999999\r\n")


@pytest.mark.parametrize("data", [
    b"*1\r\n$" + b"1" * 62,            # 63-byte header line, CRLF not here yet
    b"*1\r\n$4\r\nPI",
])
def test_resp_header_limit_still_allows_incomplete(data):
    with pytest.raises(IncompleteRequest):
        MiniRESP(**LIMITED).parser(data)


def test_resp_values_at_the_limits_are_accepted():
    resp = MiniRESP(**LIMITED)
    value = b"v" * MiB
    assert resp.parser(encode([b"SET", b"k", value]))[0] == [b"SET", b"k", value]
    args = [b"x"] * 1024
    assert resp.parser(encode(args))[0] == args


def test_resp_defaults_are_unlimited():
    resp = MiniRESP()
    assert resp.parser(encode([b"ECHO", b"v" * (2 * MiB)]))[0][1] == b"v" * (2 * MiB)
    with pytest.raises(IncompleteRequest):
        resp.parser(b"*" + b"1" * 1000)   # long header without CRLF: still just incomplete


# --------------------------------------------------------------------------
# 2. process_one_command (unit)
# --------------------------------------------------------------------------

def test_process_one_command_handles_exactly_one_command():
    redis, resp = MiniRedis(), MiniRESP()
    buffer = encode([b"SET", b"k", b"v"]) + encode([b"GET", b"k"])
    first_end = len(encode([b"SET", b"k", b"v"]))

    assert process_one_command(buffer, 0, redis, resp) == (b"+OK\r\n", first_end, False)
    assert process_one_command(buffer, first_end, redis, resp) == (bulk(b"v"), len(buffer), False)
    with pytest.raises(IncompleteRequest):
        process_one_command(buffer, len(buffer), redis, resp)


@pytest.mark.parametrize("data, consumed, close", [
    (encode([b"FOO"]), True, False),         # ValueError: consume, keep connection
    (encode([]), True, False),               # empty command: ValueError
    (b"+garbage\r\n", False, True),          # ProtocolError: close
])
def test_process_one_command_error_semantics(data, consumed, close):
    reply, next_idx, must_close = process_one_command(data, 0, MiniRedis(), MiniRESP())
    assert reply.startswith(b"-ERR ")
    assert next_idx == (len(data) if consumed else 0)
    assert must_close is close


def test_process_one_command_incomplete_raises():
    with pytest.raises(IncompleteRequest):
        process_one_command(PARTIAL_GET, 0, MiniRedis(), MiniRESP())


# --------------------------------------------------------------------------
# 3. Phase 2 behaviour over the async server
# --------------------------------------------------------------------------

def test_phase2_buffering_and_errors(async_server):
    port = async_server()
    with Client(port) as c:
        assert c.command(b"SET", b"name", b"john") == b"+OK\r\n"
        c.send_raw(PARTIAL_GET)                     # fragmented: no early reply
        c.assert_no_reply()
        c.send_raw(b"me\r\n")
        assert c.read_reply() == bulk(b"john")
        c.send_raw(PING * 3 + PARTIAL_GET)          # pipelined + incomplete tail
        assert [c.read_reply() for _ in range(3)] == [PONG] * 3
        c.assert_no_reply()
        c.send_raw(b"me\r\n")
        assert c.read_reply() == bulk(b"john")
        assert c.command(b"FOO").startswith(b"-ERR ")   # invalid command keeps connection
        assert c.command(b"PING") == PONG
    with Client(port) as c:
        c.send_raw(PING + b"+garbage\r\n")          # malformed: earlier reply, error, close
        assert c.read_reply() == PONG
        expect_error_then_close(c, b"Expected")


# --------------------------------------------------------------------------
# 4. Concurrency
# --------------------------------------------------------------------------

def test_idle_and_stalled_clients_do_not_block_others(async_server):
    port = async_server()
    with Client(port) as idle, Client(port) as stalled:
        stalled.send_raw(b"*3\r\n$3\r\nSET\r\n$1\r\nx")      # half a request, never finished
        with Client(port) as a:
            assert a.command(b"SET", b"shared", b"1") == b"+OK\r\n"
        with Client(port) as b:
            assert b.command(b"GET", b"shared") == bulk(b"1")
        assert idle.command(b"GET", b"shared") == bulk(b"1")  # sees the other clients' write
        assert idle.command(b"GET", b"x") == b"$-1\r\n"       # stalled SET never executed


def test_many_concurrent_clients_no_crosstalk(async_server):
    port = async_server()

    def worker(i: int) -> None:
        with Client(port) as c:
            for n in range(50):
                key, value = f"k{i}".encode(), f"{i}:{n}".encode()
                assert c.command(b"SET", key, value) == b"+OK\r\n"
                assert c.command(b"GET", key) == bulk(value)

    with ThreadPoolExecutor(max_workers=20) as pool:
        for future in [pool.submit(worker, i) for i in range(20)]:
            future.result()


def test_max_clients_rejects_then_recovers(async_server):
    port = async_server(Limits(max_clients=3))
    clients = [Client(port) for _ in range(3)]
    try:
        for c in clients:
            assert c.command(b"PING") == PONG
        with Client(port) as extra:
            expect_error_then_close(extra, b"max number of clients")
        clients.pop().sock.close()
        time.sleep(0.2)                                       # let the server see the disconnect
        with Client(port) as again:
            assert again.command(b"PING") == PONG
    finally:
        for c in clients:
            c.sock.close()


def test_non_reading_client_does_not_block_others(async_server):
    port = async_server()
    with Client(port) as hog:
        hog.command(b"SET", b"big", b"v" * MiB)
        hog.sock.settimeout(1)
        try:
            for _ in range(200):                              # ~200 MiB of replies, never read
                hog.send_raw(encode([b"GET", b"big"]))
        except (socket.timeout, OSError):
            pass
        with Client(port) as other:
            start = time.perf_counter()
            assert other.command(b"PING") == PONG
            assert time.perf_counter() - start < 0.5


# --------------------------------------------------------------------------
# 5. Limits over TCP
# --------------------------------------------------------------------------

@pytest.mark.parametrize("payload, contains", [
    (b"*1025\r\n", b"Array length"),
    (b"*2\r\n$3\r\nSET\r\n$1048577\r\n", b"Bulk string length"),
    (b"*" + b"1" * 70, b"header exceeds"),
], ids=["array", "bulk", "header"])
def test_oversized_request_gets_error_and_close(async_server, payload, contains):
    port = async_server()
    with Client(port) as c:
        c.send_raw(PING + payload)
        assert c.read_reply() == PONG                         # earlier request still answered
        expect_error_then_close(c, contains)
    with Client(port) as c:
        assert c.command(b"PING") == PONG                     # server unaffected


def test_receive_buffer_limit(async_server):
    port = async_server(Limits(max_buffer=64 * 1024, max_bulk_len=MiB))
    with Client(port) as c:
        # legal per-field (bulk <= 1 MiB) but larger than the 64 KiB receive buffer
        c.send_raw(b"*2\r\n$4\r\nECHO\r\n$100000\r\n" + b"x" * (64 * 1024 + 1))
        expect_error_then_close(c, b"receive buffer limit")


def test_largest_allowed_value_round_trips(async_server):
    port = async_server()
    value = bytes(range(256)) * (MiB // 256)                  # exactly 1 MiB, every byte value
    with Client(port) as c:
        assert c.command(b"SET", b"big", value) == b"+OK\r\n"
        assert c.command(b"GET", b"big") == bulk(value)
