"""Network tests for server.py (Phase 2).

process_buffer is tested directly with plain bytes. Everything else runs a real
server in a background thread on a free port and talks to it over TCP.
"""
import shutil
import socket
import subprocess
import threading
import time

import pytest

from main import MiniRedis
from resp import MiniRESP
from server import process_buffer, serve_forever

HOST = "127.0.0.1"
CRLF = b"\r\n"
PING = b"*1\r\n$4\r\nPING\r\n"
PONG = b"+PONG\r\n"


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def encode(args: list[bytes]) -> bytes:
    """Build a RESP request the way a client would (independent of MiniRESP)."""
    out = b"*" + str(len(args)).encode() + CRLF
    for arg in args:
        out += b"$" + str(len(arg)).encode() + CRLF + arg + CRLF
    return out


def bulk(value: bytes) -> bytes:
    return b"$" + str(len(value)).encode() + CRLF + value + CRLF


class Client:
    """A tiny test client that reads replies one at a time from the byte stream.

    It never assumes one recv() == one reply, because TCP doesn't preserve boundaries.
    """

    def __init__(self, port: int):
        self.sock = socket.create_connection((HOST, port), timeout=2)
        self.buf = b""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.sock.close()

    def send_raw(self, data: bytes) -> None:
        self.sock.sendall(data)

    def command(self, *args: bytes) -> bytes:
        self.send_raw(encode(list(args)))
        return self.read_reply()

    def _fill(self) -> None:
        chunk = self.sock.recv(4096)
        if not chunk:
            raise ConnectionError("server closed the connection")
        self.buf += chunk

    def _read_line(self) -> bytes:
        while CRLF not in self.buf:
            self._fill()
        line, _, self.buf = self.buf.partition(CRLF)
        return line

    def read_reply(self) -> bytes:
        """Return one complete RESP reply, including its CRLFs."""
        line = self._read_line()
        if line.startswith(b"$") and line != b"$-1":
            length = int(line[1:])
            while len(self.buf) < length + 2:
                self._fill()
            data, self.buf = self.buf[:length + 2], self.buf[length + 2:]
            return line + CRLF + data
        return line + CRLF

    def assert_no_reply(self, wait: float = 0.3) -> None:
        """Fail if the server sends anything within `wait` seconds."""
        assert self.buf == b""
        self.sock.settimeout(wait)
        try:
            data = self.sock.recv(1)
        except socket.timeout:
            return
        finally:
            self.sock.settimeout(2)
        pytest.fail(f"expected no reply yet, got {data!r}")

    def assert_closed_by_server(self) -> None:
        assert self.buf == b""
        assert self.sock.recv(1) == b""


@pytest.fixture
def server():
    """Start serve_forever on a free port with one shared MiniRedis. Yields the port."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind((HOST, 0))
    listener.listen()
    port = listener.getsockname()[1]
    thread = threading.Thread(
        target=serve_forever, args=(listener, MiniRedis(), MiniRESP()), daemon=True
    )
    thread.start()
    yield port
    listener.close()
    thread.join(timeout=2)


# --------------------------------------------------------------------------
# 1. process_buffer without sockets (spec 3.1-3.5, 4.1)
# --------------------------------------------------------------------------

PARTIAL_GET = b"*2\r\n$3\r\nGET\r\n$4\r\nna"

@pytest.mark.parametrize("data, replies, remaining, close", [
    (b"", b"", b"", False),
    (PING, PONG, b"", False),
    (PARTIAL_GET, b"", PARTIAL_GET, False),                 # incomplete: no reply, keep bytes
    (PING + PING, PONG + PONG, b"", False),                 # pipelined
    (PING + PARTIAL_GET, PONG, PARTIAL_GET, False),         # complete + incomplete
], ids=["empty", "one", "incomplete", "pipelined", "complete+incomplete"])
def test_process_buffer(data, replies, remaining, close):
    assert process_buffer(data, MiniRedis(), MiniRESP()) == (replies, remaining, close)


# --------------------------------------------------------------------------
# 2. Commands and ordering over TCP (spec 6)
# --------------------------------------------------------------------------

def test_all_six_commands_over_tcp(server):
    with Client(server) as c:
        assert c.command(b"PING") == PONG
        assert c.command(b"ECHO", b"hello") == bulk(b"hello")
        assert c.command(b"SET", b"k", b"v") == b"+OK\r\n"
        assert c.command(b"GET", b"k") == bulk(b"v")
        assert c.command(b"EXISTS", b"k") == b":1\r\n"
        assert c.command(b"DEL", b"k") == b":1\r\n"
        assert c.command(b"EXISTS", b"k") == b":0\r\n"
        assert c.command(b"GET", b"k") == b"$-1\r\n"


def test_many_commands_on_one_connection_keep_order(server):
    with Client(server) as c:
        for i in range(50):
            value = str(i).encode()
            assert c.command(b"SET", b"counter", value) == b"+OK\r\n"
            assert c.command(b"GET", b"counter") == bulk(value)


# --------------------------------------------------------------------------
# 3. Buffering over TCP (spec 3.3-3.5)
# --------------------------------------------------------------------------

def test_fragmented_request_is_not_executed_early(server):
    with Client(server) as c:
        c.command(b"SET", b"name", b"john")
        c.send_raw(PARTIAL_GET)
        c.assert_no_reply()                    # incomplete: nothing sent, nothing run
        c.send_raw(b"me\r\n")
        assert c.read_reply() == bulk(b"john")
        c.assert_no_reply()                    # exactly one reply


def test_request_sent_one_byte_at_a_time(server):
    with Client(server) as c:
        c.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        for byte in encode([b"SET", b"k", b"a\r\nb"]):
            c.send_raw(bytes([byte]))
        assert c.read_reply() == b"+OK\r\n"
        assert c.command(b"GET", b"k") == bulk(b"a\r\nb")
        c.assert_no_reply()


def test_pipelined_requests_in_one_send(server):
    with Client(server) as c:
        c.send_raw(encode([b"SET", b"k", b"1"]) + encode([b"GET", b"k"]) + PING + encode([b"DEL", b"k"]))
        assert [c.read_reply() for _ in range(4)] == [b"+OK\r\n", bulk(b"1"), PONG, b":1\r\n"]
        c.assert_no_reply()


def test_complete_request_followed_by_incomplete(server):
    with Client(server) as c:
        c.command(b"SET", b"name", b"john")
        c.send_raw(PING + PARTIAL_GET)
        assert c.read_reply() == PONG          # the complete one is answered right away
        c.assert_no_reply()
        c.send_raw(b"me\r\n")
        assert c.read_reply() == bulk(b"john")


# --------------------------------------------------------------------------
# 4. Connections and persistence (spec 1)
# --------------------------------------------------------------------------

def test_data_persists_across_connections(server):
    with Client(server) as a:
        assert a.command(b"SET", b"k", b"from-a") == b"+OK\r\n"
    with Client(server) as b:
        assert b.command(b"GET", b"k") == bulk(b"from-a")
        assert b.command(b"DEL", b"k") == b":1\r\n"
    with Client(server) as c:
        assert c.command(b"EXISTS", b"k") == b":0\r\n"


def test_disconnect_mid_request_discards_its_buffer(server):
    with Client(server) as a:
        a.send_raw(b"*3\r\n$3\r\nSET\r\n$1\r\nk")    # half a SET, then disconnect
    with Client(server) as b:
        assert b.command(b"PING") == PONG           # b's buffer doesn't start with a's leftovers
        assert b.command(b"GET", b"k") == b"$-1\r\n"  # the half SET was never executed


# --------------------------------------------------------------------------
# 5. Errors (spec 4.2-4.4)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("garbage", [
    b"+garbage\r\n",                 # not an array
    b"*1\r\n$abc\r\n",               # bad bulk length
    b"*1\r\n$4\r\nPINGXX",           # missing CRLF after data
    b"GET k\r\n",                    # inline command, not RESP
])
def test_malformed_request_gets_error_then_connection_closes(server, garbage):
    with Client(server) as c:
        c.send_raw(PING + garbage)
        assert c.read_reply() == PONG                # earlier request still answered
        error = c.read_reply()
        assert error.startswith(b"-ERR ")
        assert error.count(b"\r") == 1 and error.count(b"\n") == 1
        c.assert_closed_by_server()


def test_server_keeps_accepting_after_malformed_client(server):
    with Client(server) as bad:
        bad.send_raw(b"+garbage\r\n")
        assert bad.read_reply().startswith(b"-ERR ")
    with Client(server) as good:
        assert good.command(b"PING") == PONG


@pytest.mark.parametrize("args", [
    [b"FOO"],                        # unsupported command
    [b"GET"],                        # too few arguments
    [b"SET", b"k", b"v", b"extra"],  # too many arguments
    [],                              # empty command (*0)
], ids=["unknown", "too-few", "too-many", "empty"])
def test_invalid_command_keeps_connection_open(server, args):
    with Client(server) as c:
        error = c.command(*args)
        assert error.startswith(b"-ERR ")
        assert error.count(b"\r") == 1 and error.count(b"\n") == 1
        assert c.command(b"PING") == PONG            # same connection still works


# --------------------------------------------------------------------------
# 6. Binary safety (spec 5)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("key, value", [
    (b"\x00\xff\xfe", b"\x80\x81\x00"),          # non-UTF-8 and null bytes
    (b"line\r\nbreak", b"value\r\nwith\r\nCRLF"),
    (b"key with spaces", b"john smith"),
    (b"", b"empty key"),
    (b"empty-value", b""),
    ("café".encode(), "naïve ☕".encode()),       # multi-byte UTF-8: length counts bytes
    (b"big", bytes(range(256)) * 400),           # 100 KB, every byte value
], ids=["non-utf8", "crlf", "spaces", "empty-key", "empty-value", "utf8", "large"])
def test_binary_keys_and_values(server, key, value):
    with Client(server) as c:
        assert c.command(b"SET", key, value) == b"+OK\r\n"
        assert c.command(b"GET", key) == bulk(value)
        assert c.command(b"ECHO", value) == bulk(value)
        assert c.command(b"EXISTS", key) == b":1\r\n"


# --------------------------------------------------------------------------
# 7. redis-cli compatibility (spec 6)
# --------------------------------------------------------------------------

@pytest.mark.skipif(shutil.which("redis-cli") is None, reason="redis-cli not installed")
def test_redis_cli(server):
    def cli(*args: str) -> str:
        result = subprocess.run(
            ["redis-cli", "-h", HOST, "-p", str(server), *args],
            capture_output=True, text=True, timeout=5,
        )
        return result.stdout.strip()

    assert cli("PING") == "PONG"
    assert cli("SET", "name", "john smith") == "OK"
    assert cli("GET", "name") == "john smith"
    assert cli("EXISTS", "name") == "1"
    assert cli("DEL", "name") == "1"
    assert "ERR" in cli("FOO")
