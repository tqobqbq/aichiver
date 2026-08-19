from __future__ import annotations

from collections.abc import Mapping
import argparse
import importlib
import json
import os
import selectors
import signal
import struct
import subprocess
import sys
import time

from aichiver.site_ai.runtime.limits import DEFAULT_WORKER_RESULT_MAX_BYTES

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
            "aichiver.site_ai.runtime.execution_entrypoint:"
            "dispatch_execution_envelope"
        ),
        timeout_seconds: float = 300.0,
        worker_exit_grace_seconds: float = 1.0,
        cleanup_grace_seconds: float = 2.0,
        envelope_max_bytes: int = 1 * 1024 * 1024,
        result_max_bytes: int = DEFAULT_WORKER_RESULT_MAX_BYTES,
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
        self.envelope_max_bytes = _positive_limit(
            envelope_max_bytes,
            "envelope_max_bytes",
        )
        self.result_max_bytes = _positive_limit(
            result_max_bytes,
            "result_max_bytes",
        )

    def execute(self, envelope: Mapping[str, object]) -> object:
        payload = _encode_envelope(envelope, maximum=self.envelope_max_bytes)
        request_read, request_write = os.pipe()
        result_read, result_write = os.pipe()
        process: subprocess.Popen[bytes] | None = None
        result_payload: bytes | None = None
        try:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "aichiver.site_ai.runtime.worker",
                    "--child",
                    str(request_read),
                    str(result_write),
                    self.target,
                    str(self.envelope_max_bytes),
                    str(self.result_max_bytes),
                ],
                stdin=subprocess.DEVNULL,
                stdout=None,
                stderr=None,
                close_fds=True,
                pass_fds=(request_read, result_write),
                start_new_session=True,
            )
            os.close(request_read)
            request_read = -1
            os.close(result_write)
            result_write = -1
            _write_frame(request_write, payload, maximum=self.envelope_max_bytes)
            os.close(request_write)
            request_write = -1
            deadline = time.monotonic() + self.timeout_seconds
            try:
                result_payload = _read_frame_until(
                    result_read,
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

            # A frame is provisional until the worker and its known process
            # group have been reaped. Cooperative children use os._exit; a
            # result-then-hang is terminated before its result is delivered.
            try:
                return_code = process.wait(timeout=self.worker_exit_grace_seconds)
            except subprocess.TimeoutExpired:
                return_code = _terminate_and_reap(
                    process,
                    term_grace=self.cleanup_grace_seconds,
                )
            else:
                _terminate_process_group(
                    process.pid,
                    term_grace=self.cleanup_grace_seconds,
                )
            if return_code != 0 and result_payload is None:
                raise WorkerCrashed(
                    f"trusted package worker exited after its result (exit={return_code})"
                )
            return _decode_result(result_payload)
        finally:
            for descriptor in (request_read, request_write, result_read, result_write):
                if descriptor >= 0:
                    try:
                        os.close(descriptor)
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
    target: str,
    envelope_max_bytes: int,
    result_max_bytes: int,
) -> None:
    status = 1
    try:
        payload = _read_frame(request_fd, maximum=envelope_max_bytes)
        envelope = _decode_json(payload, label="envelope")
        if not isinstance(envelope, dict):
            raise WorkerProtocolError("worker envelope must be a JSON object")
        callable_target = _load_target(target)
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
        for descriptor in (request_fd, result_fd):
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
        return json.loads(
            payload,
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        ValueError,
        RecursionError,
    ) as exc:
        raise WorkerProtocolError(f"worker {label} is invalid strict JSON") from exc


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"non-finite JSON number: {value}")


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


def _read_frame_until(descriptor: int, *, maximum: int, deadline: float) -> bytes:
    header = _read_exact_until(descriptor, _FRAME_HEADER.size, deadline)
    (length,) = _FRAME_HEADER.unpack(header)
    if length > maximum:
        raise WorkerProtocolError("control frame exceeds its configured maximum")
    return _read_exact_until(descriptor, length, deadline)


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


def _read_exact_until(descriptor: int, length: int, deadline: float) -> bytes:
    chunks: list[bytes] = []
    remaining = length
    selector = selectors.DefaultSelector()
    selector.register(descriptor, selectors.EVENT_READ)
    try:
        while remaining:
            timeout = deadline - time.monotonic()
            if timeout <= 0 or not selector.select(timeout):
                raise TimeoutError("control frame read timed out")
            chunk = os.read(descriptor, remaining)
            if not chunk:
                raise EOFError("control frame ended early")
            chunks.append(chunk)
            remaining -= len(chunk)
    finally:
        selector.close()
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


def _positive_seconds(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} must be numeric")
    result = float(value)
    if not 0 < result <= 86_400:
        raise ValueError(f"{label} must be in (0, 86400]")
    return result


def _positive_limit(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{label} must be an integer")
    if not 1 <= value <= 2**31 - 1:
        raise ValueError(f"{label} must be in 1..{2**31 - 1}")
    return value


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
    parser.add_argument("target")
    parser.add_argument("envelope_max_bytes", type=int)
    parser.add_argument("result_max_bytes", type=int)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    arguments = _parse_child_args(list(sys.argv[1:] if argv is None else argv))
    child_main(
        arguments.request_fd,
        arguments.result_fd,
        arguments.target,
        arguments.envelope_max_bytes,
        arguments.result_max_bytes,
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
