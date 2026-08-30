from __future__ import annotations

from collections.abc import Mapping
import argparse
import importlib
import json
import os
import selectors
import signal
import socket
import struct
import subprocess
import sys
import time

from aichiver.site_ai.runtime.limits import (
    DEFAULT_WORKER_RESULT_MAX_BYTES,
    require_positive_int32,
)
from aichiver.site_ai.runtime.learning_rpc.codec import (
    FrameBuffer,
    frame_payload as _frame_learning_payload,
)
from aichiver.site_ai.runtime.learning_rpc.contracts import (
    LEARNING_RPC_FRAME_MAX_BYTES,
    LEARNING_RPC_MAX_REQUESTS,
    LEARNING_RPC_READ_CHUNK_BYTES,
    LearningRpcHandler,
    LearningRpcCodecError,
)
from aichiver.site_ai.runtime.learning_rpc.parent import LearningRpcParent
from aichiver.site_ai.runtime.learning_rpc.proxy import (
    LearningRpcProxy,
    bind_learning_proxy,
)
from aichiver.site_ai.runtime.private_result import (
    PrivateProcessResult,
    decode_private_process_result,
)
from aichiver.strict_json import strict_json_loads

_FRAME_HEADER = struct.Struct("!I")


class WorkerError(RuntimeError):
    pass


class WorkerProtocolError(WorkerError):
    pass


class WorkerCrashed(WorkerError):
    pass


class WorkerTimedOut(WorkerError):
    pass


class WorkerExecutionError(WorkerError):
    def __init__(self, error_kind: str, message: str) -> None:
        self.error_kind = error_kind
        self.worker_message = message
        super().__init__(f"{error_kind}: {message}")


class TrustedPackageWorker:
    """Launch one ordinary, fully trusted process for one operation."""

    def __init__(
        self,
        *,
        target: str = (
            "aichiver.composition.execution_worker_entrypoint:"
            "dispatch_execution_envelope"
        ),
        timeout_seconds: float = 300.0,
        worker_exit_grace_seconds: float = 1.0,
        cleanup_grace_seconds: float = 2.0,
        envelope_max_bytes: int = 1 * 1024 * 1024,
        result_max_bytes: int = DEFAULT_WORKER_RESULT_MAX_BYTES,
        learning_handler: LearningRpcHandler | None = None,
        learning_rpc_max_bytes: int = LEARNING_RPC_FRAME_MAX_BYTES,
        learning_rpc_max_requests: int = LEARNING_RPC_MAX_REQUESTS,
    ) -> None:
        self.target = _target_path(target)
        self.timeout_seconds = _positive_seconds(timeout_seconds, "timeout_seconds")
        self.worker_exit_grace_seconds = _positive_seconds(
            worker_exit_grace_seconds,
            "worker_exit_grace_seconds",
        )
        self.cleanup_grace_seconds = _positive_seconds(
            cleanup_grace_seconds,
            "cleanup_grace_seconds",
        )
        self.envelope_max_bytes = require_positive_int32(
            envelope_max_bytes,
            "envelope_max_bytes",
        )
        self.result_max_bytes = require_positive_int32(
            result_max_bytes,
            "result_max_bytes",
        )
        self.learning_handler = _learning_handler(learning_handler)
        self.learning_rpc_max_bytes = require_positive_int32(
            learning_rpc_max_bytes,
            "learning_rpc_max_bytes",
        )
        if self.learning_rpc_max_bytes > LEARNING_RPC_FRAME_MAX_BYTES:
            raise ValueError(
                "learning_rpc_max_bytes exceeds the protocol hard limit"
            )
        self.learning_rpc_max_requests = require_positive_int32(
            learning_rpc_max_requests,
            "learning_rpc_max_requests",
        )
        if self.learning_rpc_max_requests > LEARNING_RPC_MAX_REQUESTS:
            raise ValueError(
                "learning_rpc_max_requests exceeds the protocol hard limit"
            )

    def execute(self, envelope: Mapping[str, object]) -> object:
        payload = _encode_envelope(envelope, maximum=self.envelope_max_bytes)
        request_read, request_write = os.pipe()
        result_read, result_write = os.pipe()
        learning_parent: socket.socket | None = None
        learning_child: socket.socket | None = None
        learning_session: LearningRpcParent | None = None
        if self.learning_handler is not None:
            learning_parent, learning_child = socket.socketpair()
            learning_session = LearningRpcParent(
                self.learning_handler,
                maximum=self.learning_rpc_max_bytes,
                max_requests=self.learning_rpc_max_requests,
            )
        process: subprocess.Popen[bytes] | None = None
        result_payload: bytes | None = None
        deadline = time.monotonic() + self.timeout_seconds
        try:
            learning_fd = -1 if learning_child is None else learning_child.fileno()
            inherited_fds = (request_read, result_write)
            if learning_fd >= 0:
                inherited_fds += (learning_fd,)
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "aichiver.site_ai.runtime.worker",
                    "--child",
                    str(request_read),
                    str(result_write),
                    str(learning_fd),
                    self.target,
                    str(self.envelope_max_bytes),
                    str(self.result_max_bytes),
                    str(self.learning_rpc_max_bytes),
                    repr(deadline),
                ],
                stdin=subprocess.DEVNULL,
                stdout=None,
                stderr=None,
                close_fds=True,
                pass_fds=inherited_fds,
                start_new_session=True,
            )
            if learning_child is not None:
                learning_child.close()
                learning_child = None
            os.close(request_read)
            request_read = -1
            os.close(result_write)
            result_write = -1
            _write_frame(request_write, payload, maximum=self.envelope_max_bytes)
            os.close(request_write)
            request_write = -1
            try:
                result_payload = _read_result_serving_learning(
                    process,
                    result_read,
                    learning_parent,
                    learning_session,
                    maximum=self.result_max_bytes,
                    deadline=deadline,
                )
            except TimeoutError as exc:
                _terminate_and_reap(
                    process,
                    term_grace=self.cleanup_grace_seconds,
                )
                raise WorkerTimedOut("trusted package operation timed out") from exc
            except (EOFError, OSError, WorkerProtocolError) as exc:
                return_code = _terminate_and_reap(
                    process,
                    term_grace=self.cleanup_grace_seconds,
                )
                raise WorkerCrashed(
                    "trusted package worker ended without a complete result "
                    f"(exit={return_code})"
                ) from exc

            try:
                return_code = _reap_after_result(
                    process,
                    deadline=deadline,
                    exit_grace=self.worker_exit_grace_seconds,
                    cleanup_grace=self.cleanup_grace_seconds,
                )
            except TimeoutError as exc:
                raise WorkerTimedOut(
                    "trusted package operation timed out after its result"
                ) from exc
            if return_code != 0:
                raise WorkerCrashed(
                    f"trusted package worker exited after its result (exit={return_code})"
                )
            result = _decode_result(result_payload)
            _require_operation_active(learning_session, deadline=deadline)
            if _is_private_process_result(result):
                receipt = decode_private_process_result(result)
                _require_operation_active(learning_session, deadline=deadline)
                reservation_tokens = _private_reservation_tokens(receipt)
                _require_operation_active(learning_session, deadline=deadline)
                if learning_session is None:
                    if reservation_tokens:
                        raise WorkerProtocolError(
                            "worker retained fast-feedback reservations while "
                            "learning was disabled"
                        )
                    return receipt
                try:
                    learning_session.complete_fast_feedback(
                        reservation_tokens,
                        known_commit=receipt.known_commit,
                        deadline=deadline,
                    )
                except TimeoutError as exc:
                    raise WorkerTimedOut(
                        "trusted package operation timed out before result acceptance"
                    ) from exc
                except (LearningRpcCodecError, TypeError, ValueError) as exc:
                    raise WorkerProtocolError(
                        "worker returned invalid fast-feedback reservations"
                    ) from exc
                return receipt
            if learning_session is not None and not learning_session.close():
                raise WorkerProtocolError(
                    "worker fast-feedback reservations could not be cancelled"
                )
            _require_operation_active(learning_session, deadline=deadline)
            return result
        finally:
            if learning_session is not None:
                learning_session.close()
            for descriptor in (request_read, request_write, result_read, result_write):
                if descriptor >= 0:
                    try:
                        os.close(descriptor)
                    except OSError:
                        pass
            for endpoint in (learning_parent, learning_child):
                if endpoint is None:
                    continue
                try:
                    endpoint.close()
                except OSError:
                    pass
            if process is not None and process.poll() is None:
                _terminate_and_reap(
                    process,
                    term_grace=self.cleanup_grace_seconds,
                )


def child_main(
    request_fd: int,
    result_fd: int,
    learning_fd: int,
    target: str,
    envelope_max_bytes: int,
    result_max_bytes: int,
    learning_rpc_max_bytes: int,
    deadline: float,
) -> None:
    status = 1
    learning: LearningRpcProxy | None = None
    try:
        if learning_fd >= 0:
            learning = LearningRpcProxy.from_fd(
                learning_fd,
                deadline=deadline,
                maximum=learning_rpc_max_bytes,
            )
            learning_fd = -1
        payload = _read_frame(request_fd, maximum=envelope_max_bytes)
        envelope = _decode_json(payload, label="envelope")
        if not isinstance(envelope, dict):
            raise WorkerProtocolError("worker envelope must be a JSON object")
        callable_target = _load_target(target)
        if learning is None:
            value = callable_target(envelope)
        else:
            with bind_learning_proxy(learning):
                value = callable_target(envelope)
        response = {"ok": True, "value": value}
        encoded = _encode_json(response, maximum=result_max_bytes, label="result")
        _write_frame(result_fd, encoded, maximum=result_max_bytes)
        status = 0
    except BaseException as failure:
        try:
            response = {
                "ok": False,
                "error": {
                    "kind": _error_kind(failure),
                    "message": _error_message(failure),
                },
            }
            encoded = _encode_json(
                response,
                maximum=result_max_bytes,
                label="error result",
            )
            _write_frame(result_fd, encoded, maximum=result_max_bytes)
            status = 0
        except BaseException:
            status = 1
    finally:
        if learning is not None:
            learning.close()
        for descriptor in (request_fd, result_fd, learning_fd):
            try:
                os.close(descriptor)
            except OSError:
                pass
        os._exit(status)


def _load_target(value: str):
    module_name, separator, attribute_name = _target_path(value).partition(":")
    if not separator:
        raise WorkerProtocolError("worker target must use module:attribute")
    module = importlib.import_module(module_name)
    target = getattr(module, attribute_name, None)
    if not callable(target):
        raise WorkerProtocolError("worker target is not callable")
    return target


def _encode_envelope(
    envelope: Mapping[str, object],
    *,
    maximum: int,
) -> bytes:
    if not isinstance(envelope, Mapping):
        raise TypeError("worker envelope must be a mapping")
    return _encode_json(dict(envelope), maximum=maximum, label="envelope")


def _encode_json(value: object, *, maximum: int, label: str) -> bytes:
    try:
        payload = json.dumps(
            value,
            ensure_ascii=True,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("ascii")
    except (TypeError, ValueError) as exc:
        raise WorkerProtocolError(f"worker {label} is not strict JSON") from exc
    if len(payload) > maximum:
        raise WorkerProtocolError(f"worker {label} exceeds {maximum} bytes")
    return payload


def _decode_result(payload: bytes) -> object:
    value = _decode_json(payload, label="result")
    if not isinstance(value, dict) or set(value) not in (
        {"ok", "value"},
        {"ok", "error"},
    ):
        raise WorkerProtocolError("worker result has an invalid shape")
    if value.get("ok") is True:
        return value["value"]
    if value.get("ok") is not False or not isinstance(value.get("error"), dict):
        raise WorkerProtocolError("worker result has an invalid outcome")
    error = value["error"]
    if set(error) != {"kind", "message"}:
        raise WorkerProtocolError("worker error has an invalid shape")
    kind = error["kind"]
    message = error["message"]
    if not isinstance(kind, str) or not kind.isidentifier() or len(kind) > 80:
        raise WorkerProtocolError("worker error kind is invalid")
    if not isinstance(message, str) or len(message.encode("utf-8")) > 4_096:
        raise WorkerProtocolError("worker error message is invalid")
    raise WorkerExecutionError(kind, message)


def _decode_json(payload: bytes, *, label: str) -> object:
    try:
        return strict_json_loads(payload)
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        ValueError,
        RecursionError,
    ) as exc:
        raise WorkerProtocolError(f"worker {label} is invalid strict JSON") from exc


def _write_frame(descriptor: int, payload: bytes, *, maximum: int) -> None:
    if len(payload) > maximum:
        raise WorkerProtocolError("control frame exceeds its configured maximum")
    data = _FRAME_HEADER.pack(len(payload)) + payload
    view = memoryview(data)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise EOFError("control frame write ended early")
        view = view[written:]


def _read_frame(descriptor: int, *, maximum: int) -> bytes:
    header = _read_exact(descriptor, _FRAME_HEADER.size)
    (length,) = _FRAME_HEADER.unpack(header)
    if length > maximum:
        raise WorkerProtocolError("control frame exceeds its configured maximum")
    return _read_exact(descriptor, length)


def _read_result_serving_learning(
    process: subprocess.Popen[bytes],
    result_fd: int,
    learning_socket: socket.socket | None,
    learning: LearningRpcParent | None,
    *,
    maximum: int,
    deadline: float,
) -> bytes:
    """Multiplex the final result and operation-local learning requests."""

    result_frames = FrameBuffer(maximum)
    if (learning_socket is None) is not (learning is None):
        raise TypeError("learning socket and session must be enabled together")
    learning_frames = None if learning is None else FrameBuffer(learning.maximum)
    selector = selectors.DefaultSelector()
    selector.register(result_fd, selectors.EVENT_READ, "result")
    if learning_socket is not None:
        selector.register(learning_socket, selectors.EVENT_READ, "learning")
    learning_open = learning_socket is not None
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("control frame read timed out")
            events = selector.select(min(remaining, 0.05))
            if not events:
                if process.poll() is not None:
                    raise EOFError("worker exited before its complete result")
                continue
            for key, _mask in events:
                if key.data == "result":
                    chunk = os.read(result_fd, LEARNING_RPC_READ_CHUNK_BYTES)
                    if not chunk:
                        result_frames.finish()
                        raise EOFError("control frame ended before a result")
                    try:
                        frames = result_frames.feed(chunk)
                    except LearningRpcCodecError as exc:
                        raise WorkerProtocolError(
                            "control frame exceeds its configured maximum"
                        ) from exc
                    if not frames:
                        continue
                    if len(frames) != 1 or result_frames.incomplete:
                        raise WorkerProtocolError(
                            "worker returned multiple or trailing result frames"
                        )
                    return frames[0]

                if not learning_open:
                    continue
                assert learning_socket is not None
                assert learning_frames is not None
                assert learning is not None
                try:
                    chunk = learning_socket.recv(LEARNING_RPC_READ_CHUNK_BYTES)
                except OSError:
                    learning_open = _disable_learning_socket(
                        selector,
                        learning_socket,
                    )
                    continue
                if not chunk:
                    try:
                        learning_frames.finish()
                    except EOFError:
                        pass
                    learning_open = _disable_learning_socket(
                        selector,
                        learning_socket,
                    )
                    continue
                try:
                    requests = learning_frames.feed(chunk)
                except (LearningRpcCodecError, TypeError):
                    learning_open = _disable_learning_socket(
                        selector,
                        learning_socket,
                    )
                    continue
                for request in requests:
                    try:
                        response = learning.handle(request, deadline=deadline)
                        _send_learning_response(
                            learning_socket,
                            response,
                            maximum=learning.maximum,
                            deadline=deadline,
                        )
                    except (
                        EOFError,
                        OSError,
                        TimeoutError,
                        LearningRpcCodecError,
                        TypeError,
                        ValueError,
                    ):
                        learning_open = _disable_learning_socket(
                            selector,
                            learning_socket,
                        )
                        break
            if process.poll() is not None:
                immediately_ready = selector.select(0)
                if not any(key.data == "result" for key, _mask in immediately_ready):
                    raise EOFError("worker exited before its complete result")
    finally:
        selector.close()


def _send_learning_response(
    endpoint: socket.socket,
    payload: bytes,
    *,
    maximum: int,
    deadline: float,
) -> None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("learning response exceeded the operation deadline")
    endpoint.settimeout(remaining)
    try:
        endpoint.sendall(_frame_learning_payload(payload, maximum=maximum))
    finally:
        endpoint.settimeout(None)


def _disable_learning_socket(
    selector: selectors.BaseSelector,
    endpoint: socket.socket,
) -> bool:
    try:
        selector.unregister(endpoint)
    except (KeyError, ValueError):
        pass
    try:
        endpoint.close()
    except OSError:
        pass
    return False


def _read_exact(descriptor: int, length: int) -> bytes:
    chunks: list[bytes] = []
    remaining = length
    while remaining:
        chunk = os.read(descriptor, remaining)
        if not chunk:
            raise EOFError("control frame ended early")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _terminate_and_reap(
    process: subprocess.Popen[bytes],
    *,
    term_grace: float,
) -> int:
    _signal_process_group(process.pid, signal.SIGTERM)
    try:
        return_code = process.wait(timeout=term_grace)
    except subprocess.TimeoutExpired:
        _signal_process_group(process.pid, signal.SIGKILL)
        try:
            return_code = process.wait(timeout=term_grace)
        except subprocess.TimeoutExpired:
            process.kill()
            return_code = process.wait()
    _terminate_process_group(process.pid, term_grace=term_grace)
    return int(return_code)


def _reap_after_result(
    process: subprocess.Popen[bytes],
    *,
    deadline: float,
    exit_grace: float,
    cleanup_grace: float,
) -> int:
    """Reap a provisional result without extending its operation deadline."""

    remaining = deadline - time.monotonic()
    if remaining <= 0.0:
        _terminate_and_reap(process, term_grace=cleanup_grace)
        raise TimeoutError("operation deadline expired after its result")
    try:
        return_code = process.wait(timeout=min(exit_grace, remaining))
    except subprocess.TimeoutExpired:
        return_code = _terminate_and_reap(
            process,
            term_grace=cleanup_grace,
        )
    else:
        _terminate_process_group(
            process.pid,
            term_grace=cleanup_grace,
        )
    if time.monotonic() >= deadline:
        raise TimeoutError("operation deadline expired while reaping its result")
    return int(return_code)


def _require_operation_active(
    learning_session: LearningRpcParent | None,
    *,
    deadline: float,
) -> None:
    if time.monotonic() < deadline:
        return
    if learning_session is not None and not learning_session.close():
        raise WorkerProtocolError(
            "expired worker reservations could not be cancelled"
        )
    raise WorkerTimedOut("trusted package operation timed out")


def _terminate_process_group(process_group: int, *, term_grace: float) -> None:
    if not _process_group_exists(process_group):
        return
    _signal_process_group(process_group, signal.SIGTERM)
    if _wait_process_group_gone(process_group, timeout=term_grace):
        return
    _signal_process_group(process_group, signal.SIGKILL)
    if not _wait_process_group_gone(process_group, timeout=term_grace):
        raise WorkerCrashed("trusted package process group remained after SIGKILL")


def _signal_process_group(process_group: int, signal_number: int) -> None:
    try:
        os.killpg(process_group, signal_number)
    except ProcessLookupError:
        return


def _process_group_exists(process_group: int) -> bool:
    try:
        os.killpg(process_group, 0)
    except ProcessLookupError:
        return False
    return True


def _wait_process_group_gone(process_group: int, *, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while _process_group_exists(process_group):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.01, remaining))
    return True


def _target_path(value: object) -> str:
    if not isinstance(value, str) or value.count(":") != 1:
        raise ValueError("worker target must use module:attribute")
    module, attribute = value.split(":", 1)
    if not module or any(not part.isidentifier() for part in module.split(".")):
        raise ValueError("worker target module is invalid")
    if not attribute.isidentifier():
        raise ValueError("worker target attribute is invalid")
    return value


def _learning_handler(
    value: LearningRpcHandler | None,
) -> LearningRpcHandler | None:
    if value is None:
        return None
    for name in (
        "predict_page",
        "predict_links_batch",
        "status_lineage",
        "reserve_fast_feedback",
        "commit_fast_feedback",
        "cancel_fast_feedback",
    ):
        if not callable(getattr(value, name, None)):
            raise TypeError(f"learning_handler must define {name}()")
    return value


def _is_private_process_result(value: object) -> bool:
    return isinstance(value, Mapping) and set(value) == {
        "version",
        "public_result",
        "known_commit",
        "discoveries",
        "summaries",
        "summaries_complete",
        "page_reward_observation",
    }


def _private_reservation_tokens(
    receipt: PrivateProcessResult,
) -> tuple[int, ...]:
    if type(receipt) is not PrivateProcessResult:
        raise TypeError("receipt must be PrivateProcessResult")
    tokens: list[int] = []
    for discovery in receipt.discoveries:
        token = discovery.reservation_token
        if token is None:
            raise WorkerProtocolError(
                "selected private discovery is missing its capacity reservation"
            )
        tokens.append(token)
    if len(tokens) != len(set(tokens)):
        raise WorkerProtocolError(
            "private discoveries reused a capacity reservation"
        )
    return tuple(tokens)


def _positive_seconds(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} must be numeric")
    result = float(value)
    if not 0 < result <= 86_400:
        raise ValueError(f"{label} must be in (0, 86400]")
    return result


def _error_kind(failure: BaseException) -> str:
    name = type(failure).__name__
    return name if name.isidentifier() and len(name) <= 80 else "WorkerError"


def _error_message(failure: BaseException) -> str:
    try:
        message = str(failure)
    except BaseException:
        return "worker operation failed"
    encoded = message.encode("utf-8", errors="replace")[:4_096]
    return encoded.decode("utf-8", errors="ignore") or "worker operation failed"


def _parse_child_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--child", action="store_true", required=True)
    parser.add_argument("request_fd", type=int)
    parser.add_argument("result_fd", type=int)
    parser.add_argument("learning_fd", type=int)
    parser.add_argument("target")
    parser.add_argument("envelope_max_bytes", type=int)
    parser.add_argument("result_max_bytes", type=int)
    parser.add_argument("learning_rpc_max_bytes", type=int)
    parser.add_argument("deadline", type=float)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    arguments = _parse_child_args(list(sys.argv[1:] if argv is None else argv))
    child_main(
        arguments.request_fd,
        arguments.result_fd,
        arguments.learning_fd,
        arguments.target,
        arguments.envelope_max_bytes,
        arguments.result_max_bytes,
        arguments.learning_rpc_max_bytes,
        arguments.deadline,
    )


if __name__ == "__main__":
    main()


__all__ = [
    "TrustedPackageWorker",
    "WorkerCrashed",
    "WorkerError",
    "WorkerExecutionError",
    "WorkerProtocolError",
    "WorkerTimedOut",
    "child_main",
]
