from __future__ import annotations

from collections.abc import Callable
import heapq
from threading import RLock

from webarchiver.application.frontier_types import FrontierRow, RuntimeFrontierItem
from webarchiver.candidate_discovery.fast_feedback import FAST_LANE


LoadFrontierRows = Callable[[int, int | None], list[FrontierRow]]
ProjectFrontierRows = Callable[[list[FrontierRow]], list[RuntimeFrontierItem]]
RuntimeSortKey = Callable[[RuntimeFrontierItem], tuple[int, ...]]
IsExecutable = Callable[[RuntimeFrontierItem], bool]
GetFrontierItem = Callable[[int], RuntimeFrontierItem | None]


class RuntimeFrontierQueue:
    """Process-local priority heap over `urls`, with a fast-feedback jump lane.

    Fast-lane pops still go through re-projection and the is_executable check —
    jumping the queue never bypasses domain gates or suppression.
    """

    def __init__(self, *, batch_size: int, refill_threshold: int) -> None:
        self.batch_size = batch_size
        self.refill_threshold = refill_threshold
        self._heap: list[tuple[tuple[int, ...], int]] = []
        self._seen: set[int] = set()
        self._inflight: set[int] = set()
        self._after_url_id: int | None = None
        self._lock = RLock()

    def status(self) -> dict[str, object]:
        with self._lock:
            return {
                "profile": "runtime-frontier-queue-status-v1",
                "source": "process_local_memory",
                "queue_size": len(self._heap),
                "fast_lane_size": FAST_LANE.size(),
                "inflight_count": len(self._inflight),
                "batch_size": self.batch_size,
                "refill_threshold": self.refill_threshold,
                "after_url_id": self._after_url_id,
                "ordering": "fast_lane_then_priority_heap_from_url_id_keyset_batches",
                "durable": False,
            }

    def clear(self) -> None:
        with self._lock:
            self._heap.clear()
            self._seen.clear()
            self._inflight.clear()
            self._after_url_id = None
        FAST_LANE.clear()

    def refill(
        self,
        *,
        min_size: int,
        load_rows: LoadFrontierRows,
        project_rows: ProjectFrontierRows,
        is_executable: IsExecutable,
        sort_key: RuntimeSortKey,
    ) -> dict[str, object]:
        with self._lock:
            return self._refill_locked(
                min_size=min_size,
                load_rows=load_rows,
                project_rows=project_rows,
                is_executable=is_executable,
                sort_key=sort_key,
            )

    def select(
        self,
        *,
        load_rows: LoadFrontierRows,
        project_rows: ProjectFrontierRows,
        is_executable: IsExecutable,
        sort_key: RuntimeSortKey,
        get_item: GetFrontierItem,
    ) -> tuple[RuntimeFrontierItem | None, dict[str, object]]:
        skipped_stale_ids: list[int] = []
        refill_reports: list[dict[str, object]] = []
        while True:
            source = "fast_lane"
            frontier_id = self._claim_fast_lane_id()
            if frontier_id is None:
                source = "heap"
                with self._lock:
                    if len(self._heap) <= self.refill_threshold:
                        refill_reports.append(
                            self._refill_locked(
                                min_size=self.batch_size,
                                load_rows=load_rows,
                                project_rows=project_rows,
                                is_executable=is_executable,
                                sort_key=sort_key,
                            )
                        )
                    if not self._heap:
                        return None, self._selection_report_locked(
                            status="empty",
                            selected_frontier_id=None,
                            selected_source=None,
                            skipped_stale_ids=skipped_stale_ids,
                            refill_reports=refill_reports,
                        )
                    _sort_key, frontier_id = heapq.heappop(self._heap)
                    self._seen.discard(frontier_id)
                    self._inflight.add(frontier_id)

            item = get_item(frontier_id)
            if item is not None and is_executable(item):
                with self._lock:
                    report = self._selection_report_locked(
                        status="selected",
                        selected_frontier_id=item.frontier_id,
                        selected_source=source,
                        skipped_stale_ids=skipped_stale_ids,
                        refill_reports=refill_reports,
                    )
                return item, report

            with self._lock:
                self._inflight.discard(frontier_id)
            skipped_stale_ids.append(frontier_id)

    def finish(self, frontier_id: int) -> None:
        with self._lock:
            self._inflight.discard(frontier_id)

    def snapshot_ids(self, *, limit: int) -> list[int]:
        with self._lock:
            return [frontier_id for _sort_key, frontier_id in sorted(self._heap)[:limit]]

    def _claim_fast_lane_id(self) -> int | None:
        while True:
            frontier_id = FAST_LANE.pop()
            if frontier_id is None:
                return None
            with self._lock:
                if frontier_id in self._inflight:
                    continue
                self._inflight.add(frontier_id)
                return frontier_id

    def _selection_report_locked(
        self,
        *,
        status: str,
        selected_frontier_id: int | None,
        selected_source: str | None,
        skipped_stale_ids: list[int],
        refill_reports: list[dict[str, object]],
    ) -> dict[str, object]:
        return {
            "profile": "runtime-frontier-queue-selection-v1",
            "source": "process_local_memory",
            "status": status,
            "selected_frontier_id": selected_frontier_id,
            "selected_source": selected_source,
            "queue_size": len(self._heap),
            "fast_lane_size": FAST_LANE.size(),
            "inflight_count": len(self._inflight),
            "after_url_id": self._after_url_id,
            "skipped_stale_count": len(skipped_stale_ids),
            "skipped_stale_ids": skipped_stale_ids[:25],
            "refills": refill_reports,
            "durable": False,
        }

    def _refill_locked(
        self,
        *,
        min_size: int,
        load_rows: LoadFrontierRows,
        project_rows: ProjectFrontierRows,
        is_executable: IsExecutable,
        sort_key: RuntimeSortKey,
    ) -> dict[str, object]:
        queue_size_before = len(self._heap)
        appended_count = 0
        rows_scanned = 0
        page_count = 0
        skipped_non_executable = 0
        skipped_duplicate = 0
        wrapped = False
        exhausted = False

        while len(self._heap) < min_size:
            rows = load_rows(self.batch_size, self._after_url_id)
            page_count += 1
            if not rows:
                if self._after_url_id is not None and not wrapped:
                    self._after_url_id = None
                    wrapped = True
                    continue
                exhausted = True
                break

            rows_scanned += len(rows)
            self._after_url_id = rows[-1].url.id
            for item in project_rows(rows):
                if len(self._heap) >= min_size:
                    break
                if not is_executable(item):
                    skipped_non_executable += 1
                    continue
                frontier_id = int(item.frontier_id)
                if frontier_id in self._seen or frontier_id in self._inflight:
                    skipped_duplicate += 1
                    continue
                heapq.heappush(self._heap, (sort_key(item), frontier_id))
                self._seen.add(frontier_id)
                appended_count += 1

        return {
            "profile": "runtime-frontier-queue-refill-v1",
            "source": "runtime_frontier_projection",
            "queue_storage": "process_local_memory",
            "ordering": "priority_heap_from_url_id_keyset_batches",
            "batch_size": self.batch_size,
            "target_size": min_size,
            "queue_size_before": queue_size_before,
            "queue_size_after": len(self._heap),
            "appended_count": appended_count,
            "rows_scanned": rows_scanned,
            "page_count": page_count,
            "wrapped": wrapped,
            "exhausted": exhausted,
            "after_url_id": self._after_url_id,
            "skipped_non_executable_count": skipped_non_executable,
            "skipped_duplicate_count": skipped_duplicate,
            "durable": False,
        }


__all__ = ["RuntimeFrontierQueue"]
