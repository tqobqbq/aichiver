# Site-AI authoring quickstart

This is the operating procedure. The turn prompt owns task context, tool access, deliverable
format and the terminal protocol. `script-design-principles.md` owns design and acceptance
preferences. `--api` owns interface and runtime semantics. Examples below illustrate those
sources; they do not introduce additional requirements.

## Tools

Use the provided system Python: interpreter isolation flags can hide installed packages or
supplied source paths. Keep command output bounded to keys, counts, headers and short samples;
write large bodies to files. Use deeper source only to answer a concrete unresolved question.

- `python3 "$AICHIVER_SITE_AI_AUTHORING_EVIDENCE_TOOL" captures --apex-domain-id ID --kind all --limit 8`
  lists graph-verified captures and their request identities and metadata.
- `python3 "$AICHIVER_SITE_AI_AUTHORING_EVIDENCE_TOOL" export --kind get --capture-id ID --output FILE`
  writes the raw body. Its metadata preserves the content-encoding suffix; `--api archive` and
  `--api types.FetchedResponse` describe access and decoding.
- `python3 "$AICHIVER_SITE_AI_AUTHORING_EVIDENCE_TOOL" apexes --query KEYWORD --limit 20` searches
  hostnames by literal case-insensitive substring. Results include apex_id, package_id/state,
  blacklist/status, authoring_job and package_writer. Try brand, product and observed API/media
  hostnames: related domains need not share a substring. Use focused SQL for other questions
  (`psql --dbname "$DATABASE_URL"`), within the current turn's access policy.
- `python3 "$AICHIVER_SITE_AI_AUTHORING_CANDIDATE_TOOL" --api` lists topics. `--api TOPIC`,
  `--api site lifecycle db`, `--api http.get` or `--api types.FetchedResponse` returns current semantics and signatures
  without executing candidate code.
- `python3 "$AICHIVER_SITE_AI_AUTHORING_PROXY_TOOL" list`, followed by
  `python3 "$AICHIVER_SITE_AI_AUTHORING_PROXY_TOOL" run --route NAME -- COMMAND`, selects an
  authoring route. `NAME=direct` clears inherited provider proxies. Switch routes after repeated
  direct failures; retained evidence may answer the question when live access is unavailable.
  Web search and mature implementations may also help resolve concrete questions.

## Discovery: choose the package

1. Apply the principles injected in the turn prompt, then read `catalog.json` and the relevant
   released sources it identifies.
2. Inspect a few retained captures and look up related domains with the evidence tool. Gather
   enough evidence to apply the principles' Discovery criteria.
3. Return the decision object specified by the turn prompt. Example:
   `{"action":"reuse","package_id":12,"apex_id":null,"reason":"..."}`.

## Authoring: build, check, submit

1. Read the shared notes working copy. Inspect retained captures, then probe remaining questions
   with live access. Record observations in the evidence directory supplied by the host.
2. Read `--api site lifecycle db` and the capabilities used by the implementation.
   For accounts or login, query `--api auth.ensure_login` for the callback contract and example;
   `--api auth` and `--api http` describe storage and HTTP sessions.
3. Build the first working path required by the principles. Package 0 (`router.py`, `lifecycle.py`,
   `default_site.py`) is an available example. Minimal routing syntax:

   ```python
   # router.py
   from .site import SITE

   PROCESS_URL_CONCURRENCY = 2


   def select(url, function_name, kwargs):
       return getattr(SITE, function_name)(**kwargs)
   ```

   ```python
   # site.py
   from site_package_sdk import DefaultSiteScript

   SITE = DefaultSiteScript()
   ```


   `--api site` describes the methods you may override or implement directly.
4. Implement validation coverage according to the principles. On the application database,
   `lifecycle.trial` uses genuine live or retained source evidence through the real implementation.
   It may read retained Captures and exercise parsing/storage with those facts, or use genuine HTTP.
   Do not replace SDK/transport functions or inject artificial responses, failures or counter probes
   in this trial. Validation rolls back its SQL transaction; files, network and quota effects remain.

   Fixture replay, fault injection and committed-call checks belong in a standalone evidence script
   using the disposable `--api testing` sandbox. This example replaces only external HTTP transport
   and reads back committed business data before and after restarting the Runtime:

   ```python
   # Evidence script outside the generated package; not lifecycle.py.
   import os
   from pathlib import Path
   from unittest.mock import patch

   import httpx
   from aichiver.authoring.testing import sandbox
   from site_package_sdk import ProcessUrlRequest

   PAGE_URL = "https://example.com/item/1"
   PAGE = Path(os.environ["AICHIVER_EVIDENCE_DIR"]) / "retained-body.bin"


   def transport(client, request):
       assert str(request.url) == PAGE_URL, request.url
       return httpx.Response(
           200, stream=httpx.ByteStream(PAGE.read_bytes()),
           headers={"Content-Type": "text/html; charset=UTF-8"},
       )


   request = ProcessUrlRequest(url=PAGE_URL, url_id=0, apex_domain_id=1, apex_hostname="example.com")
   with patch.object(httpx.HTTPTransport, "handle_request", transport), sandbox(apexes={1: "example.com"}) as test:
       result = test.process(request)
       assert result.outcome == "completed", result
       first = test.sql("SELECT title FROM my_items WHERE source_url = :url", {"url": PAGE_URL})
       assert first == [{"title": "Expected title"}], first
       test.restart()
       assert test.sql("SELECT title FROM my_items WHERE source_url = :url", {"url": PAGE_URL}) == first
       # Exercise the same production entry again for the candidate's reentry contract.
   ```

   Export the retained body and its actual response metadata with the evidence tool first; adapt
   status, headers, dependency responses, business query and expected value to that evidence.
   Do not claim reentry, scheduler behavior or complete dependency coverage from this example alone.
   Keep real SDK/database/Artifact behavior; inspect observations and save evidence before sandbox exit.
5. Read `--api frontend ui`. Run `python3 "$AICHIVER_SITE_AI_AUTHORING_CANDIDATE_TOOL" --init-ui NAME`
   to copy the shared home/settings/operations assets and descriptor before writing custom assets.
   Wire `aichiver.package_ui.Frontend` into `frontend.read`; the `ui` reference gives exact data shapes,
   callbacks and a routing example. Add custom pages as relative navigation links and handle their
   data/media with the usual frontend routes. The tool does not overwrite existing files.
6. Write OPERATIONS.md for the shared Operations page and update SITE_NOTES.md using the sections specified in the turn prompt. Apply the principles'
   notes and acceptance requirements to its contents and the shared notes working copy.
7. Run `python3 "$AICHIVER_SITE_AI_AUTHORING_CANDIDATE_TOOL"` for fixed files, frontend descriptor and static assets,
   and the presence of SITE_NOTES.md, without importing candidate code. Python syntax is checked along actual
   import paths during validation, not by compiling every `.py` file.
   Use `--validate` (the host supplies AICHIVER_TARGET_PACKAGE_ID) on a runnable checkpoint or to investigate a
   lifecycle error; run it serially and do not edit the source meanwhile. Lifecycle effects are
   documented by `--api lifecycle`. The report separates prepare/trial SDK requests and retains
   completed stages on failure. It checks the rollback lifecycle; committed-call persistence
   and scheduler reentry remain unverified unless separately checked. Counts alone do not prove
   trial coverage.
8. Submit using the turn's terminal protocol. For example:
   `{"action":"submit","reason":"Entities stored and read back in trial; committed-call reentry remains unverified","bind_apexes":[]}`.
   Submission does not require a prior `--validate`: the host validates the exact commit and
   returns failures to the conversation. An unchanged commit with the same failure twice ends
   the job with its workspace retained for explicit retry; repeated identical submission-check
   failures likewise retain the workspace.

For repair turns, use the feedback and scene instructions in the current prompt. Shared Package 0
uses its specific deliverable contract and the principles' Package 0 applicability rules.
