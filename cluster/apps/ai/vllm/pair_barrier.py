"""Generation-aware startup rendezvous for the two GLM vLLM ranks.

This best-effort barrier prevents a replacement rank from joining the previous
Deployment generation's TCPStore during an orderly rollout. It is only a
startup guard: it is not an atomic distributed commit, does not provide
runtime high availability, and does not restart a failed vLLM rank.

The generation value is hashed before it is sent. The rank-0 listener and all
accepted sockets are non-inheritable and are closed before this function
returns, so the subsequent vLLM exec does not retain the barrier port.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import socket
import time
from typing import Any


DEFAULT_PORT = 25054
PROTOCOL = "vllm-pair-barrier/1"
MAX_MESSAGE_BYTES = 512
ATTEMPT_TIMEOUT_SECONDS = 2.0
RETRY_SECONDS = 0.05


class _ProtocolError(RuntimeError):
    pass


def _generation_fingerprint(generation: str) -> str:
    if not isinstance(generation, str):
        raise TypeError("generation must be a string")
    encoded = generation.encode("utf-8")
    if not encoded or len(encoded) > 4096:
        raise ValueError("generation must contain between 1 and 4096 UTF-8 bytes")
    return hashlib.sha256(encoded).hexdigest()


def _message(kind: str, fingerprint: str, **extra: str) -> bytes:
    value = {
        "protocol": PROTOCOL,
        "type": kind,
        "generation": fingerprint,
        **extra,
    }
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def _receive(connection: socket.socket, deadline: float) -> dict[str, Any]:
    data = bytearray()
    while b"\n" not in data:
        _arm(connection, deadline)
        part = connection.recv(MAX_MESSAGE_BYTES + 1 - len(data))
        if not part:
            raise _ProtocolError("peer closed before completing a barrier message")
        data.extend(part)
        if len(data) > MAX_MESSAGE_BYTES:
            raise _ProtocolError("barrier message exceeds the size limit")
    line, remainder = bytes(data).split(b"\n", 1)
    if remainder:
        raise _ProtocolError("peer sent barrier phases out of order")
    try:
        value = json.loads(line)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _ProtocolError("peer sent an invalid barrier message") from exc
    if not isinstance(value, dict):
        raise _ProtocolError("peer sent a non-object barrier message")
    return value


def _expect(message: dict[str, Any], kind: str, fingerprint: str) -> None:
    if message.get("type") == "reject":
        reason = message.get("reason", "unspecified")
        raise _ProtocolError(f"peer rejected the barrier attempt: {reason}")
    if message.get("protocol") != PROTOCOL:
        raise _ProtocolError("barrier protocol mismatch")
    if message.get("type") != kind:
        raise _ProtocolError(f"expected barrier phase {kind}")
    if message.get("generation") != fingerprint:
        raise _ProtocolError("generation mismatch")


def _arm(connection: socket.socket, deadline: float) -> None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("startup barrier deadline expired")
    connection.settimeout(min(ATTEMPT_TIMEOUT_SECONDS, remaining))


def _send(
    connection: socket.socket,
    kind: str,
    fingerprint: str,
    deadline: float,
) -> None:
    _arm(connection, deadline)
    connection.sendall(_message(kind, fingerprint))


def _read(
    connection: socket.socket,
    kind: str,
    fingerprint: str,
    deadline: float,
) -> None:
    _arm(connection, deadline)
    _expect(_receive(connection, deadline), kind, fingerprint)


def _reject(
    connection: socket.socket,
    fingerprint: str,
    reason: str,
    deadline: float,
) -> None:
    try:
        _arm(connection, deadline)
        connection.sendall(_message("reject", fingerprint, reason=reason))
    except OSError:
        pass


def _head_attempt(
    connection: socket.socket,
    remote_ip: str,
    worker_ip: str,
    fingerprint: str,
    deadline: float,
) -> None:
    if remote_ip != worker_ip:
        _reject(connection, fingerprint, "unexpected peer address", deadline)
        raise _ProtocolError("unexpected peer address")

    _arm(connection, deadline)
    hello = _receive(connection, deadline)
    if hello.get("protocol") != PROTOCOL:
        _reject(connection, fingerprint, "protocol mismatch", deadline)
        raise _ProtocolError("barrier protocol mismatch")
    if hello.get("type") != "hello":
        _reject(connection, fingerprint, "unexpected phase", deadline)
        raise _ProtocolError("expected barrier phase hello")
    if hello.get("generation") != fingerprint:
        _reject(connection, fingerprint, "generation mismatch", deadline)
        raise _ProtocolError("generation mismatch")

    # READY confirms both peers speak the protocol; COMMIT confirms the worker
    # received READY. RELEASE/ACK/COMPLETE ensures both sides observe multiple
    # phases during an orderly rollout. Abrupt process or node loss remains the
    # responsibility of vLLM's TCPStore and Kubernetes restart handling.
    _send(connection, "ready", fingerprint, deadline)
    _read(connection, "commit", fingerprint, deadline)
    _send(connection, "release", fingerprint, deadline)
    _read(connection, "ack", fingerprint, deadline)
    _send(connection, "complete", fingerprint, deadline)


def _worker_attempt(
    connection: socket.socket,
    fingerprint: str,
    deadline: float,
) -> None:
    _send(connection, "hello", fingerprint, deadline)
    _read(connection, "ready", fingerprint, deadline)
    _send(connection, "commit", fingerprint, deadline)
    _read(connection, "release", fingerprint, deadline)
    _send(connection, "ack", fingerprint, deadline)
    # COMPLETE can only be sent after rank 0 consumes ACK. Unlike a bare EOF,
    # it cannot be confused with rank-0 process death during the final phase.
    _read(connection, "complete", fingerprint, deadline)


def _timeout(role: str, last_error: BaseException | None) -> TimeoutError:
    detail = f"; last attempt: {last_error}" if last_error is not None else ""
    return TimeoutError(
        f"{role} timed out waiting for its matching startup generation{detail}"
    )


def _remember(
    previous: BaseException | None, current: BaseException
) -> BaseException:
    # Preserve a meaningful peer rejection instead of replacing it with the
    # routine accept timeout or connection refusal that follows peer exit.
    if isinstance(previous, _ProtocolError) and not isinstance(current, _ProtocolError):
        return previous
    return current


def _sleep_until_retry(deadline: float) -> None:
    remaining = deadline - time.monotonic()
    if remaining > 0:
        time.sleep(min(RETRY_SECONDS, remaining))


def synchronize(
    rank: int | str,
    head_ip: str,
    worker_ip: str,
    generation: str,
    timeout: float = 900,
    port: int = DEFAULT_PORT,
) -> None:
    """Wait until rank 0 and rank 1 present the same deployment generation.

    Rank 0 binds the head address and accepts only the worker address. Rank 1
    binds its outgoing connection to the worker address and connects to the
    head. Mismatched or interrupted attempts are rejected and retried until
    the shared monotonic deadline, allowing an old peer to be replaced.

    The caller must supply one explicit rollout fingerprint shared by both
    Deployments. Their individual pod-template-hash values are not suitable:
    rank-specific pod templates naturally produce different hashes.
    """

    try:
        normalized_rank = int(rank)
    except (TypeError, ValueError) as exc:
        raise ValueError("rank must be 0 or 1") from exc
    if normalized_rank not in (0, 1) or str(rank) not in ("0", "1"):
        raise ValueError("rank must be 0 or 1")
    head_ip = str(ipaddress.IPv4Address(head_ip))
    worker_ip = str(ipaddress.IPv4Address(worker_ip))
    if head_ip == worker_ip:
        raise ValueError("head_ip and worker_ip must be different")
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise ValueError("timeout must be a positive finite number")
    if (
        isinstance(port, bool)
        or not isinstance(port, int)
        or not 1 <= port <= 65535
    ):
        raise ValueError("port must be an integer between 1 and 65535")

    fingerprint = _generation_fingerprint(generation)
    deadline = time.monotonic() + float(timeout)
    last_error: BaseException | None = None

    if normalized_rank == 0:
        listener: socket.socket | None = None
        while listener is None:
            candidate = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            candidate.set_inheritable(False)
            candidate.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                candidate.bind((head_ip, port))
                candidate.listen(4)
                listener = candidate
            except OSError as exc:
                candidate.close()
                last_error = _remember(last_error, exc)
                if time.monotonic() >= deadline:
                    raise _timeout("rank 0", last_error) from exc
                _sleep_until_retry(deadline)

        with listener:
            while time.monotonic() < deadline:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                listener.settimeout(min(ATTEMPT_TIMEOUT_SECONDS, remaining))
                try:
                    connection, address = listener.accept()
                except socket.timeout as exc:
                    last_error = _remember(last_error, exc)
                    continue
                connection.set_inheritable(False)
                with connection:
                    try:
                        _head_attempt(
                            connection,
                            address[0],
                            worker_ip,
                            fingerprint,
                            deadline,
                        )
                    except (OSError, _ProtocolError, TimeoutError) as exc:
                        last_error = _remember(last_error, exc)
                        continue
                    return
        raise _timeout("rank 0", last_error)

    while time.monotonic() < deadline:
        connection = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        connection.set_inheritable(False)
        try:
            connection.bind((worker_ip, 0))
            _arm(connection, deadline)
            connection.connect((head_ip, port))
            _worker_attempt(connection, fingerprint, deadline)
            return
        except (OSError, _ProtocolError, TimeoutError) as exc:
            last_error = _remember(last_error, exc)
        finally:
            connection.close()
        _sleep_until_retry(deadline)
    raise _timeout("rank 1", last_error)
