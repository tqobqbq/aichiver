"""Create and control the current package's periodic tasks.

The host calls ``periodic.NAME(**kwargs)`` with ``apex_id`` for an apex-bound plan.
``register`` creates a plan or changes its interval without touching its enabled state
or next run; ``list`` includes disabled plans; ``enable`` runs a plan now by default and
reschedules one interval from now with ``run_now=False``; ``disable`` keeps the plan.
A task returning None or ``PeriodicResult.completed()`` runs again after its interval;
``PeriodicResult.deferred(reason_code, retry_after_seconds=...)`` commits progress and
runs again after that delay, keeping the interval. HTTP quota denial raises
RateLimitDeferred immediately. Catch it to finish any business bookkeeping and return
the matching deferral, or let it propagate: the host defers the plan without pausing
the package or requesting repair. Earlier committed stages survive; an unfinished
transaction rolls back. Check child process_url results and propagate their deferrals.
"""

from .rpc import expose

register = expose("periodic.register")
get = expose("periodic.get")
list = expose("periodic.list")
unregister = expose("periodic.unregister")
enable = expose("periodic.enable")
disable = expose("periodic.disable")

__all__ = ["get", "list", "register", "unregister", "enable", "disable"]
