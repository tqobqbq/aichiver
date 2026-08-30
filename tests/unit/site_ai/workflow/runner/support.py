from __future__ import annotations

class _Worker:
    def __init__(self, result: object) -> None:
        self.result = result
        self.envelopes: list[dict[str, object]] = []

    def execute(self, envelope):
        self.envelopes.append(dict(envelope))
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


class _Heartbeat:
    def __init__(self) -> None:
        self.events: list[str] = []

    def renew_now(self) -> None:
        self.events.append("renew")

    def pause(self) -> None:
        self.events.append("pause")

    def resume(self) -> None:
        self.events.append("resume")

    def stop(self) -> None:
        self.events.append("stop")

    def raise_if_failed(self) -> None:
        self.events.append("check")


def _backend_terminated(_session, _operation) -> bool:
    return True
