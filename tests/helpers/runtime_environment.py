"""Host-side environment for Runtime contract tests, without a database.

Test packages reach the host through ``expose("tests.host")(name, *args)``;
the call is answered by the ``host`` handler given to the environment.
"""

from __future__ import annotations

from contextlib import contextmanager
from copy import copy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from aichiver.packages.rpc import register


@register("tests.host")
def _host(context, name, *args):
    return context.host(context.package_id, name, *args)


@register("tests.context")
def _context(context, field):
    return {
        "revision": context.revision,
        "commit": context.invocation.commit,
        "entry": context.invocation.entry,
    }[field]


class BasicEnvironment:
    def __init__(self, snapshot, runtime, *, host=None, record=None, cancel=None) -> None:
        self.snapshot = snapshot
        self.runtime = runtime
        self._host = host
        self._record = record or (lambda event: None)
        self._cancel = cancel or (lambda: None)

    @contextmanager
    def operation(self, invocation, cancellation, admit, observations, *, before_commit=None):
        self._record("open")
        with TemporaryDirectory(prefix="aichiver-test-call-") as scratch:
            context = SimpleNamespace(
                package_id=self.snapshot.package_id,
                revision=self.snapshot.revision,
                invocation=invocation,
                scratch=Path(scratch),
                resources=Path(scratch),
                host=self._serve,
                packages=SimpleNamespace(can_admit_url=lambda url: admit([url])[0]),
                stages=SimpleNamespace(call=lambda method, invoke: invoke()),
            )
            try:
                yield context
                if invocation.commit:
                    if before_commit is not None:
                        before_commit(context)
                    with cancellation.commit_scope():
                        self._record("commit")
            finally:
                self._record("release")

    def _serve(self, package_id, name, *args):
        if self._host is None:
            raise LookupError(f"no test host function: {name}")
        return self._host(package_id, name, *args)

    def after_call(self, result) -> None:
        self._record("result")

    def cancel(self) -> None:
        self._cancel()

    def fork(self):
        return copy(self)

    def join(self, child, child_observations, observations):
        pass


def environment(**options):
    """Return a Runtime environment factory configured with ``options``."""
    return lambda snapshot, runtime: BasicEnvironment(snapshot, runtime, **options)
