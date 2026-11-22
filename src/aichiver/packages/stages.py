"""Short SDK transactions and explicit, SQL-only business stages."""

from contextlib import contextmanager

from aichiver.packages.contracts import PackageContractError


class OperationStages:
    def __init__(self, session, cancellation, *, atomic, connect, settle, committed, rolled_back):
        self.session = session
        self.cancellation = cancellation
        self.atomic = atomic
        self.connect = connect
        self.settle = settle
        self.committed = committed
        self.rolled_back = rolled_back
        self.business = False
        self._savepoint = None
        self._depth = 0

    def call(self, method, invoke):
        if method in {"db.begin", "db.commit", "db.rollback"}:
            return invoke()
        if self.business and not method.startswith("db."):
            raise PackageContractError("db.transaction() is SQL-only; call HTTP/archive/other SDK helpers outside it")
        uses_database = (method != "urls.stage_fetch_failure" and (
            method.startswith(("db.", "auth.", "archive.", "urls.", "periodic.", "packages."))
            or method in {"http.get_rate_limit", "http.set_rate_limit"}
        ))
        if self.atomic and uses_database:
            self.connect()
        if self.atomic or self.business or self._depth or not uses_database:
            return invoke()
        with self._stage():
            return invoke()

    @contextmanager
    def _stage(self):
        self.connect()
        self._depth += 1
        try:
            yield
            self._commit()
        except BaseException:
            self.settle(self.session.rollback)
            self.rolled_back()
            raise
        finally:
            self._depth -= 1

    def _commit(self):
        with self.cancellation.commit_scope(final=False):
            self.settle(self.session.commit)
        self.committed()

    def begin(self):
        if self.business or self._depth:
            raise PackageContractError("db.transaction() cannot be nested or opened inside an SDK callback")
        self.connect()
        self._savepoint = self.session.begin_nested() if self.atomic else None
        self.business = True

    def commit(self):
        if not self.business:
            raise PackageContractError("no active db.transaction()")
        try:
            if self._savepoint is not None:
                self._savepoint.commit()
            else:
                self._commit()
        except BaseException:
            self.rollback()
            raise
        else:
            self.business = False
            self._savepoint = None

    def rollback(self):
        if not self.business:
            raise PackageContractError("no active db.transaction()")
        try:
            if self._savepoint is not None:
                self._savepoint.rollback()
            else:
                self.settle(self.session.rollback)
                self.rolled_back()
        finally:
            self.business = False
            self._savepoint = None

    def check_finished(self):
        if self.business:
            raise PackageContractError("db.transaction() was left open")
