# Graph Boundary

`src/webarchiver/graph/` is intentionally empty today.

Do not add a generic graph store until one concrete product path requires it.
The current topic frontier writes accepted candidates to `get_urls` (identity
plus admission score columns; scheduling is the sweep's round scan, with no
state columns); it does not persist a source-target link graph.

## Graph Types

Keep these concepts separate:

- Link graph: page/source URL to discovered target URL edges, crawl depth, anchor
  and admission evidence.
- Site structure graph: site-level sections, pagination, archives, calendars,
  tag/category pages, and crawl scheduling topology.
- Template graph: template/codec relationships, wrapper trees, hole scopes,
  drift residuals, and route package evolution.

## Current Boundary

- Candidate discovery diagnostics belong in `candidate_discovery/` and
  `application/frontier_*`.
- Template/codec structure belongs in `site_ai/template_tree/`.
- Route package lifecycle belongs in `route_packages/lifecycle.py` and
  site-AI-specific governance modules.

Only create code under `src/webarchiver/graph/` after choosing exactly one graph
type above and defining its persisted rows, retention policy, and operator view.
