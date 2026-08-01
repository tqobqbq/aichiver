# Route Package Runtime Tree

This example documents the route package shape under the configured `scripts_root`. The working-tree directories are local runtime files, but an approved AI package must also have an exact Git commit published under `refs/webarchiver/site-ai/packages/<package_id>`; the database stores that commit as approval evidence. The default package may additionally be tracked on the normal branch.

```text
<scripts_root>/
├── site_packages/
│   ├── global_notes.md
│   ├── global_prompt.md
│   ├── knowledge/
│   │   ├── index.md
│   │   └── candidate/         (apex-private unreviewed knowledge)
│   └── 42/
│       ├── manifest.json
│       ├── router.py
│       ├── 0.py
│       ├── 0.codec.html
│       ├── plans.py            (optional)
│       ├── quality_cases.jsonl
│       ├── notes/
│       │   ├── known_failures.md
│       │   ├── local_notes.md
│       │   └── route_notes.md
│       ├── prompts/
│       │   └── local_prompt.md
│       ├── reviews/
│       │   └── review_history.jsonl
│       └── scripts/
│           └── migrations.py
```

The autonomous generation path builds the review package outside the repository:

```text
<agent_run_root>/                 (default: <repo-parent>/.webarchiver-site-ai/runs)
└── <run_id>/
    └── drafts/
        └── <folder_key>/
            └── site_package/
                └── 42/
                    └── ... same package shape before approval ...
```

`42` is the route package `script_id`; it is independent of `apex_domain_id`. `manifest.json` is the audit surface and must name `router.py` as the router entrypoint. `router.py` exports `route_url(url)`, which returns a package-relative numbered crawler such as `0.py`.

Each AI-generated numbered crawler owns the same-number codec file, for example `1.py` and `1.codec.html`. The hand-written default `site_packages/0/0.py` is the explicit raw-capture baseline (`codec_records=False`) and has no codec. The loader attaches a script contract report to imported modules; `webarchiver script-doctor <path>` can be used on a numbered crawler or on `router.py` to inspect hooks, capabilities, DDL intent, and render entrypoints.

`plans.py` exists only when the package declares active crawl plans. Materialization copies the author's `plans.py` to the package root and records each declaration in `manifest.json` under `plans` (entries such as `plans.py:incremental`); the matching `crawl_plans` scheduler rows are upserted only at approval time (promotion), so a staging trial never schedules anything.

`scripts/migrations.py` is a fixed code-owned scaffold written by materialization. The `site_packages/` root also carries `global_prompt.md` / `global_notes.md`; these are legacy admin/review assets, not generation-agent knowledge. Approved and candidate reusable knowledge lives under `site_packages/knowledge/` with the scope rules enforced by `site_ai/review_assets.py`.

After approval, promotion copies the reviewed package to `<scripts_root>/site_packages/<script_id>`. The `.site_ai_staging/` path remains available through a legacy helper but is not used by the current autonomous generation workflow.
