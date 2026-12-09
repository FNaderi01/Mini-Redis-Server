"""Concurrent Mini Redis server on a single-threaded asyncio event loop.

- One handler coroutine per client, each with its own receive buffer.
- One shared MiniRedis instance. Commands execute synchronously inside
  process_one_command(), which contains no await, so every command is atomic
  with respect to other clients (command-level linearizability).
- Suspension points exist only between commands: reader.read(), writer.drain()
  and the explicit asyncio.sleep(0) after each batch.
"""
import asyncio
import logging
from dataclasses import dataclass

from main import MiniRedis
from resp import IncompleteRequest, MiniRESP, ProtocolError

log = logging.getLogger("async_server")

MAX_CLIENTS_ERROR = b"-ERR max number of clients reached\r\n"


@dataclass(frozen=True)
class Limits:
    max_buffer: int = 2 * 1024 * 1024      # receive buffer per client
    max_bulk_len: int = 1024 * 1024        # bulk string payload
    max_array_len: int = 1024              # elements per request
    max_header_len: int = 64               # "*<n>" / "$<n>" line, excluding CRLF
    read_size: int = 4096                  # bytes per reader.read()
    max_clients: int = 100                 # concurrent connections


def process_one_command(buffer: bytes, idx: int, redis: MiniRedis, resp: MiniRESP) -> tuple[bytes, int, bool]:
    """Parse, execute and serialize exactly one command starting at buffer[idx].

    Returns (reply, next_idx, close_connection).
    Raises IncompleteRequest if the command at idx is not complete yet.
    Error semantics match server.process_buffer():
      ProtocolError -> error reply, close
      ValueError    -> error reply, command consumed, keep connection
      TypeError     -> error reply, close
    """
    try:
        args, end = resp.parser(buffer, idx)
    except ProtocolError as e:
        return resp.serialize_error(str(e)), idx, True

    try:
        cmd_type, result = redis.process_command(args)
    except ValueError as e:     # parser already ran, so this can't be a ProtocolError
        return resp.serialize_error(str(e)), end, False
    except TypeError as e:
        return resp.serialize_error(str(e)), end, True
    return resp.serialize(cmd_type, result), end, False


async def _close_writer(writer: asyncio.StreamWriter, send_eof: bool) -> None:
    """Best-effort close. send_eof mirrors server.py's shutdown(SHUT_WR)."""
    try:
        if send_eof and writer.can_write_eof():
            writer.write_eof()
    except OSError:
        pass
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass


async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                        redis: MiniRedis, resp: MiniRESP, limits: Limits) -> None:
    peer = writer.get_extra_info("peername")
    buffer = b""                # connection-local; discarded when the coroutine ends
    close = False
    try:
        while not close:
            chunk = await reader.read(limits.read_size)
            if not chunk:
                log.info("client %s disconnected", peer)
                break
            buffer += chunk

            idx = 0
            while idx < len(buffer):
                try:
                    reply, idx_next, close = process_one_command(buffer, idx, redis, resp)
                except IncompleteRequest:
                    break
                writer.write(reply)
                await writer.drain()            # backpressure; may suspend between commands
                idx = idx_next
                if close:
                    break

            if close:
                break
            buffer = buffer[idx:]               # preserve unprocessed bytes

            if len(buffer) > limits.max_buffer:
                writer.write(resp.serialize_error(
                    f"request exceeds receive buffer limit of {limits.max_buffer} bytes"))
                await writer.drain()
                close = True
                break

            await asyncio.sleep(0)              # fairness: let other clients run
    except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError) as e:
        log.info("client %s connection lost: %s", peer, e)
    except Exception:
        log.exception("unexpected error for client %s", peer)
    finally:
        await _close_writer(writer, send_eof=close)


async def start_server(host: str = "localhost", port: int = 6379, *, limits: Limits = Limits(),
                       redis: MiniRedis | None = None, sock=None) -> asyncio.Server:
    """Create (but don't run) the server. Pass `sock` to serve on a pre-bound socket."""
    redis = redis if redis is not None else MiniRedis()
    resp = MiniRESP(max_bulk_len=limits.max_bulk_len,
                    max_array_len=limits.max_array_len,
                    max_header_len=limits.max_header_len)
    active = 0                  # touched only on the event-loop thread

    async def on_connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal active
        if active >= limits.max_clients:
            log.warning("rejecting %s: max clients reached", writer.get_extra_info("peername"))
            try:
                writer.write(MAX_CLIENTS_ERROR)
                await writer.drain()
            except OSError:
                pass
            await _close_writer(writer, send_eof=True)
            return
        active += 1
        try:
            log.info("connection from %s", writer.get_extra_info("peername"))
            await handle_client(reader, writer, redis, resp, limits)
        finally:
            active -= 1

    if sock is not None:
        return await asyncio.start_server(on_connect, sock=sock)
    return await asyncio.start_server(on_connect, host, port)


async def main(host: str = "localhost", port: int = 6379, limits: Limits = Limits()) -> None:
    server = await start_server(host, port, limits=limits)
    log.info("listening on %s", ", ".join(str(s.getsockname()) for s in server.sockets))
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
