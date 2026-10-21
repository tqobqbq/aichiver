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
  `--api http.get` or `--api types.FetchedResponse` returns current semantics and signatures
  without executing candidate code.
- `python3 "$AICHIVER_SITE_AI_AUTHORING_PROXY_TOOL" list`, followed by
  `python3 "$AICHIVER_SITE_AI_AUTHORING_PROXY_TOOL" run --route NAME -- COMMAND`, selects an
  authoring route. `NAME=direct` clears inherited provider proxies. Switch routes after repeated
  direct failures; retained evidence may answer the question when live access is unavailable.
  Web search and mature implementations may also help resolve concrete questions.

## Discovery: choose the package

1. Read the principles file named in the turn prompt, then `catalog.json` and the relevant
   released sources it identifies.
2. Inspect a few retained captures and look up related domains with the evidence tool. Gather
   enough evidence to apply the principles' Discovery criteria.
3. Return the decision object specified by the turn prompt. Example:
   `{"action":"reuse","package_id":12,"apex_id":null,"reason":"..."}`.

## Authoring: build, check, submit

1. Read the shared notes working copy. Inspect retained captures, then probe remaining questions
   with live access. Record observations in the evidence directory supplied by the host.
2. Read `--api site`, `--api lifecycle`, `--api db` and the capabilities used by the implementation.
   For accounts, persistent Cookie storage or login, also read `--api auth` and `--api http`.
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
4. Implement trial coverage according to the principles. This example replaces HTTP at its
   boundary for a coroutine entrypoint and reads back stored data:

   ```python
   # lifecycle.py
   from unittest.mock import patch

   from site_package_sdk import CaptureRef, FetchedResponse, ProcessUrlRequest
   from site_package_sdk.aio import archive, db, http

   from . import router

   PAGE_URL = "https://example.com/item/1"
   PAGE = CaptureRef("get", 7123456789)  # listed by the evidence tool


   def prepare() -> None:
       return None


   async def trial() -> None:
       saved = await archive.read(url=PAGE_URL, capture=PAGE)

       async def fetch(url, **options):
           assert url == PAGE_URL, url
           return FetchedResponse(
               requested_url=url, request_method="GET", request_body=None,
               request_content_type=None, body=saved.body, status_code=saved.status_code,
               content_type=saved.content_type, final_url=saved.final_url,
               content_encoding=saved.content_encoding,
           )

       request = ProcessUrlRequest(url=PAGE_URL, url_id=0, apex_domain_id=0, apex_hostname="example.com")
       with patch.object(http, "get", fetch):
           result = await router.select(PAGE_URL, "process_url", {"request": request})
       assert result.outcome == "completed", result
       titles = await db.scalars("SELECT title FROM my_items WHERE source_url = :url", {"url": PAGE_URL})
       assert titles == ["Expected title"], titles
   ```


   Patch `site_package_sdk.http` instead for synchronous code. Replace the example identity,
   query and expected value with evidence for this candidate.
5. Implement the applicable frontend. Use `--api frontend` for its descriptor and routes;
   `--api frontend.materialize_frontend` documents the helper for local browser preparation.
6. Update SITE_NOTES.md using the sections specified in the turn prompt. Apply the principles'
   notes and acceptance requirements to its contents and the shared notes working copy.
7. Run `python3 "$AICHIVER_SITE_AI_AUTHORING_CANDIDATE_TOOL"` for fixed files, frontend descriptor,
   Python syntax and the presence of SITE_NOTES.md, without importing candidate code.
   Use `--validate --package-id TARGET_PACKAGE_ID` on a runnable checkpoint or to investigate a
   lifecycle error; run it serially and do not edit the source meanwhile. Lifecycle effects are
   documented by `--api lifecycle`. Its report measures the whole validation and combines
   prepare/trial SDK requests; counts alone do not prove trial coverage.
8. Submit using the turn's terminal protocol. For example:
   `{"action":"submit","reason":"Entities stored and read back; trial checked reentry; published-browser checks remain pending","bind_apexes":[]}`.
   Submission does not require a prior `--validate`: the host validates the exact commit and
   returns failures to the conversation. An unchanged commit with the same failure twice ends
   the job with its workspace retained for explicit retry; repeated identical submission-check
   failures likewise retain the workspace.

For repair turns, use the feedback and scene instructions in the current prompt. Shared Package 0
uses its specific deliverable contract and the principles' Package 0 applicability rules.

## Account storage and login example

`--api auth` defines account identity, storage, callback results and validation transactions.
Use its storage functions from package frontend actions to manage accounts. `--api frontend`
defines those actions; platform account-management HTTP routes are not provided.

This coroutine example checks actual page elements, logs in only on a definite logged-out result,
then lets `auth.ensure_login` verify the session and save its complete Cookie jar. Replace the
example URLs, selectors and form fields with observed site behavior. No credentials belong in source.

```python
from urllib.parse import urlencode

from selectolax.parser import HTMLParser
from site_package_sdk.aio import auth, http


async def ensure_account(account: str) -> str:
    async def check_login() -> bool | None:
        page = await http.get("https://example.com/account")
        if page.status_code != 200:
            return None
        document = HTMLParser(page.decoded_body())
        if document.css_first("[data-current-user]") is not None:
            return True
        if document.css_first("form#login") is not None:
            return False
        return None

    async def login(credentials) -> None:
        await http.post(
            "https://example.com/login",
            body=urlencode(credentials).encode("utf-8"),
            content_type="application/x-www-form-urlencoded",
        )

    return await auth.ensure_login(
        "example.com", account, check_login=check_login, login=login,
    )
```

Use the synchronous `site_package_sdk` modules and ordinary callbacks for synchronous entries.
The helper's result is a status string, not a truth-value: continue authenticated work only when it
equals `"authenticated"`. Select the account explicitly; handle other statuses as site business
outcomes. When bypassing the helper, restore and save complete HTTP sessions with
`http.set_cookies` / `http.get_cookies` and `auth.get_cookies` / `auth.set_cookies`, as documented
by their `--api` topics. `FetchedResponse.cookies` is not an HTTP session snapshot.
