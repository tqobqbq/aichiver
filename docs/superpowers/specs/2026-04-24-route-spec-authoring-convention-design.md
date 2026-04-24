# Route Spec Authoring Convention

## Goal

Document the authoring convention for Phase 2 route specs so that current and future router.py writers understand the expected interface, freedom, and intent without imposing any schema, validation, or structural constraint on the code.

## Scope

This is a documentation-only deliverable:

- record the router.py authoring convention in the script authoring docs
- describe the interface contract (`route_url` signature, expected return values)
- describe the freedom model (scripts have full Python freedom, no spec schema enforced)
- note that other Phase 2 spec families (frontier, extraction, render) will compose against routers as opaque callable units

This explicitly does **not** include:

- new DB tables, fields, or models
- comment headers or structured annotations in router.py files
- schema validation, semantic validators, or compilers
- changes to the trust ladder or promotion flow
- any code changes whatsoever

## Convention to Document

The router.py convention covers:

1. **Entry point:** each router.py must export a callable `route_url(url, latest_state, hints)` that returns a routing decision
2. **Freedom:** the function body has unrestricted Python access — no DSL, no schema, no constraint beyond the entry point signature
3. **Return contract:** returns a routing decision object that the runtime consumes (the exact shape follows existing baseline_script_base conventions)
4. **Composability:** other Phase 2 spec families treat a router as an opaque unit — frontier, extraction, and render specs compose against the router's decisions, not its internals

## Completion Standard

This is complete when the script authoring documentation describes the router.py convention clearly enough that a new contributor can write a router without reading existing code.
