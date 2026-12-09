# Mini Redis Server

A lightweight, in-memory Redis server implemented in Python from scratch, featuring a binary-safe key-value store, RESP2 protocol handling, and concurrent client support using `asyncio`.

## Features

- Supported commands: `SET`, `GET`, `DEL`, `EXISTS`, `PING`, and `ECHO`.
- Binary-safe RESP2 parsing and serialization, with basic `redis-cli` compatibility.
- TCP stream buffering, fragmented requests, and command pipelining.
- Blocking and asynchronous TCP server implementations.
- Concurrent client handling with a shared database and sequential, atomic command execution on a single-threaded event loop.
- Per-response backpressure, cooperative scheduling, configurable request and connection limits, and client error isolation in the asynchronous server.

## Project structure

| File | Description |
| --- | --- |
| `main.py` | In-memory storage and command execution |
| `resp.py` | RESP2 parser and serializer |
| `server.py` | Blocking TCP server |
| `async_server.py` | Concurrent asyncio TCP server |
| `client.py` | Blocking demo client |
| `async_client.py` | Concurrent client and pipelining demo |
| `tests/` | Unit and TCP integration tests |

## Running the server

Requires Python 3.10 or later. No third-party runtime dependencies are required.

```bash
# Asynchronous server (recommended)
python async_server.py

# Alternatively, run the blocking server
python server.py
```

Both servers listen on `localhost:6379` by default. Run only one at a time.

Connect from another terminal using `redis-cli` (if installed):

```bash
redis-cli -h 127.0.0.1 -p 6379
```

```redis
SET name Alice
GET name
EXISTS name
DEL name
PING
ECHO "Hello World"
```

Alternatively, run `python async_client.py` with the asynchronous server to demonstrate concurrent clients and pipelining.

## Running tests

```bash
python -m pip install -r requirements-dev.txt
python -m pytest
```

The test suite covers command validation, binary safety, RESP parsing and serialization, TCP fragmentation, pipelining, concurrent clients, slow consumers, and resource limits. The `redis-cli` integration test is skipped if the client is not installed.

## Scope

This is an educational implementation of a subset of Redis. Disk persistence, transactions, key expiration, and database-wide memory limits are not implemented.

## Acknowledgments

The storage engine, RESP protocol layer, and blocking TCP server were implemented independently. Claude Opus 5.5 was used for test generation and asynchronous server implementation under my architectural direction, technical supervision, and code review.

Inspired by [Building a simple Redis server with Python](https://charlesleifer.com/blog/building-a-simple-redis-server-with-python/).
