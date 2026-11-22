"""Bound SQL expression depth and bind counts without splitting transactions."""

from collections.abc import Iterable, Iterator
from itertools import islice
from typing import TypeVar

_T = TypeVar("_T")

# PostgreSQL expands composite IN lists into nested boolean expressions.
# This bounds SQL size only; callers retain whole-operation ordering/atomicity.
SQL_BATCH_SIZE = 512


def sql_batches(values: Iterable[_T]) -> Iterator[tuple[_T, ...]]:
    items = iter(values)
    while batch := tuple(islice(items, SQL_BATCH_SIZE)):
        yield batch
