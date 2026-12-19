# Site-AI quickstart

Use system Python. In each shell set `ev="$AICHIVER_SITE_AI_AUTHORING_EVIDENCE_TOOL"`.
Keep output to counts, fields and excerpts. Use `SUBCOMMAND --help` for options.

## Discovery

1. Run `python3 "$ev" apexes --query KEYWORD` for the target apex, then brand, product and
   observed API or media domains. Search matches literal hostname substrings, ignoring case.
   Check `authoring_job` and `package_writer` even for an unbound target. Follow `snapshot_apexes`
   for related domains. Add `--detail` for all bindings and complete resolutions.
2. Run `python3 "$ev" captures --apex-domain-id ID --kind get --limit 5`. Page one method at a
   time with `--before-id ID`. Use `--detail` for full errors and request metadata.
   `python3 "$ev" export --kind get --capture-id ID --output -` streams raw bytes to stdout
   and metadata to stderr. Respect content encoding. During Discovery keep all probes read-only.
3. Only hits with a `source` directory are eligible for reuse. Inspect relevant files with
   `python3 "$ev" source packages/ID/router.py` for symbols, `--symbol Class.method` for one
   definition or `--lines --start 30 --limit 20` for an excerpt. Read original files for full lines.
   Return the turn's decision with evidence for the next step.

Use `python3 "$ev" sample --sql 'SELECT ...'` for small keyed lookups or aggregates. Use
`psql "$DATABASE_URL"` for full results within the turn's access policy. For network routing use
`python3 "$AICHIVER_SITE_AI_AUTHORING_PROXY_TOOL" list` and `run --route NAME -- COMMAND`.
The route `direct` clears inherited proxies.

## Authoring

1. Read `$AICHIVER_GLOBAL_NOTES_PATH` and relevant site notes. Use the evidence commands above.
   Export retained bodies to `$AICHIVER_EVIDENCE_DIR` with `--output FILE`, then probe open questions.
2. Set `cli="$AICHIVER_SITE_AI_AUTHORING_CANDIDATE_TOOL"`. Start with
   `python3 "$cli" --api site lifecycle db`. Combine related topics to share record definitions.
   For package HTTP run `python3 "$cli" --api http --detail` for available methods, request
   options, host defaults, quota and solver examples. Use `--api http.request` for the
   focused guide or `--api auth.ensure_login` for login. Check `--api frontend ui` before `--init-ui NAME`.
3. Implement and update the required documents. Run `python3 "$cli" --check` for package structure,
   static frontend diagnostics and direct SDK call signatures. Exercise dynamic branches separately.
   Run `--validate` serially on a stable candidate to check prepare and trial. Use genuine source
   evidence there. Only business SQL rolls back. The report shows stages and SDK counts.
4. Use `--api testing.sandbox` for committed reentry, fixture replay, fault injection and restart.
   Use `--api testing.Sandbox.defer_http` for quota deferral. In an external evidence script,
   replay an unchanged item using a transport mock backed by retained responses. Adapt the
   independent query and expected version to the evidence.

   ```python
   from aichiver.authoring.testing import sandbox

   def replay(request, item_id, expected_version, transport_mock):
       with sandbox(apexes={1: "example.com"}) as test:
           def observe():
               result = test.process(request)
               assert result.outcome == "completed", result
               rows = test.sql("SELECT version, checked_at FROM items WHERE id=:id", {"id": item_id})
               assert [row["version"] for row in rows] == [expected_version], rows
               return dict(**rows[0], http_calls=transport_mock.call_count, **test.storage_stats())

           before = observe()
           test.restart()
           after = observe()
           return {k: (v, after[k]) for k, v in before.items() if v != after[k]}
   ```

   Compare actual values to expectations for each applicable case, including a representative
   source, a normal variant and a counterexample. Save differences and limits before sandbox exit.
   This example checks one persisted version. Scheduler selection needs separate evidence.
5. For a shared-notes edit, save supporting evidence including the counterexample in
   `$AICHIVER_EVIDENCE_DIR/global-notes.md`. Submit via the turn's terminal protocol.
   The host validates the exact commit. Repeated identical submission or validation failures
   retain the workspace for explicit retry.
