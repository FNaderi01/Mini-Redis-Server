"""Demo asyncio client for async_server.py.

Start the server first:  python async_server.py
Then run:                python async_client.py [host] [port]
"""
import asyncio
import sys

CRLF = b"\r\n"


def encode(*args: bytes) -> bytes:
    """RESP array of bulk strings."""
    out = b"*%d\r\n" % len(args)
    for arg in args:
        out += b"$%d\r\n%s\r\n" % (len(arg), arg)
    return out


async def read_reply(reader: asyncio.StreamReader) -> bytes | int | None:
    """Read exactly one RESP reply from the stream."""
    line = (await reader.readuntil(CRLF))[:-2]
    kind, body = line[:1], line[1:]
    if kind == b"+":
        return body
    if kind == b"-":
        raise RuntimeError(body.decode(errors="replace"))
    if kind == b":":
        return int(body)
    if kind == b"$":
        n = int(body)
        if n == -1:
            return None
        return (await reader.readexactly(n + 2))[:-2]
    raise ValueError(f"unexpected reply: {line!r}")


class Client:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.reader, self.writer = reader, writer

    @classmethod
    async def connect(cls, host: str, port: int) -> "Client":
        reader, writer = await asyncio.open_connection(host, port)
        return cls(reader, writer)

    async def command(self, *args: bytes):
        self.writer.write(encode(*args))
        await self.writer.drain()
        return await read_reply(self.reader)

    async def pipeline(self, *commands: tuple[bytes, ...]) -> list:
        """Send all commands in one write, then read the replies in order."""
        self.writer.write(b"".join(encode(*c) for c in commands))
        await self.writer.drain()
        replies = []
        for _ in commands:
            try:
                replies.append(await read_reply(self.reader))
            except RuntimeError as e:          # -ERR replies don't stop the pipeline
                replies.append(e)
        return replies

    async def close(self) -> None:
        self.writer.close()
        await self.writer.wait_closed()


async def worker(name: str, host: str, port: int) -> None:
    """One concurrent client: writes its own key, reads it back, bumps a shared key."""
    client = await Client.connect(host, port)
    try:
        key = f"user:{name}".encode()
        await client.command(b"SET", key, name.encode())
        value = await client.command(b"GET", key)
        await client.command(b"SET", b"last_writer", name.encode())
        print(f"[{name}] GET {key!r} -> {value!r}")
    finally:
        await client.close()


async def main(host: str = "localhost", port: int = 6379) -> None:
    # 1. Ten clients connected at the same time, all sharing the same database.
    await asyncio.gather(*(worker(f"c{i}", host, port) for i in range(10)))

    # 2. A new connection sees every client's data.
    client = await Client.connect(host, port)
    try:
        print("last_writer ->", await client.command(b"GET", b"last_writer"))
        print("EXISTS user:c3 ->", await client.command(b"EXISTS", b"user:c3"))

        # 3. Pipelining: one write, replies come back in request order.
        print("pipeline ->", await client.pipeline(
            (b"PING",),
            (b"ECHO", b"hello\r\nworld"),       # binary-safe
            (b"FOO",),                         # -ERR, connection stays open
            (b"DEL", b"user:c3"),
            (b"GET", b"user:c3"),
        ))
    finally:
        await client.close()


if __name__ == "__main__":
    host = sys.argv[1] if len(sys.argv) > 1 else "localhost"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 6379
    asyncio.run(main(host, port))
