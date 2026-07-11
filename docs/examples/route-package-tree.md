# Route Package Runtime Tree

This example documents the route package shape that exists at runtime under the configured `scripts_root`. Generated package contents are local artifacts and are not committed to the repository, except for tests and templates that describe the contract.

```text
<scripts_root>/
├── site_packages/
│   └── 42/
│       ├── manifest.json
│       ├── router.py
│       ├── 0.py
│       ├── 0.codec.html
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
│           ├── autonomous_daemon.py
│           └── migrations.py
└── .site_ai_staging/
    └── 42/
        └── ... same package shape before approval ...
```

`42` is the route package `script_id`; it is independent of `apex_domain_id`. `manifest.json` is the audit surface and must name `router.py` as the router entrypoint. `router.py` exports `route_url(url)`, which returns a package-relative numbered crawler such as `0.py`.

Each numbered crawler owns the same-number codec file, for example `0.py` and `0.codec.html`. The loader attaches a script contract report to imported modules; `webarchiver script-doctor <path>` can be used on a numbered crawler or on `router.py` to inspect hooks, capabilities, DDL intent, and render entrypoints.
