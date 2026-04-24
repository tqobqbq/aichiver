# Route Package Registry Auto-Reload Locking Follow-up Design

## Goal

Keep automatic registry reload after `activate` and `rollback`, while adding a minimal in-process lock around `RoutePackageRegistry` so registry reads and reload writes cannot race within the same process.

## Scope

This follow-up change covers:

- keeping the existing API-level automatic reload after successful `activate` and `rollback`
- adding a lock inside `RoutePackageRegistry`
- protecting both `resolve()` and `reload()` through the same lock
- adding focused unit tests for the locking-integrated registry behavior

This change explicitly does **not** include:

- changing review behavior
- moving reload from API layer into service or repository
- adding cross-process synchronization
- redesigning the reload API
- adding heavy concurrency stress tests

## Design

### Lock placement

The lock lives inside `RoutePackageRegistry`.

Recommended shape:

- initialize a lock in `__init__()`
- `resolve()` acquires the lock before reading `_map`
- `reload()` acquires the lock before replacing `_map`

This keeps synchronization local to the object that owns the shared in-memory state.

### Critical section size

The database query should happen **outside** the lock.

Recommended `reload()` flow:

1. repository loads a fresh active map from the database
2. acquire the registry lock
3. replace `self._map`
4. release the lock

This keeps the lock hold time short and avoids blocking readers during database work.

### Auto-reload behavior

The current API-layer flow remains the same:

1. activate or rollback succeeds in the database
2. API handler calls `_get_registry().reload(db)`
3. success response is returned only after reload completes

This ensures that, for the current process, a successful activate/rollback response means the in-memory registry has already been refreshed.

## Concurrency Boundary

This change solves only **in-process** concurrency.

It prevents races such as:

- one request calling `resolve()` while another request is replacing `_map` in `reload()`

It does **not** solve:

- multi-process worker synchronization
- multi-host synchronization
- distributed cache invalidation

Those remain explicitly out of scope.

## Testing Strategy

Add focused tests only:

1. `RoutePackageRegistry.resolve()` still returns folder IDs correctly
2. `RoutePackageRegistry.reload()` replaces the map correctly
3. registry tests verify the object has a lock and both read/write paths go through the protected state update design
4. existing API tests continue verifying that `activate` and `rollback` call `registry.reload(db)`
5. run route-package-related tests and full unit suite

No heavy threaded stress harness is required in this phase.

## Completion Standard

This follow-up is complete when:

- `RoutePackageRegistry` has a lock protecting `_map` access
- `resolve()` and `reload()` both use the lock
- `activate` and `rollback` still auto-reload the registry
- API behavior stays the same
- route-package tests and the full unit suite pass
