"""Package used by authoring sandbox and retained-preview tests."""
import json
from pathlib import Path


def candidate(root: Path):
    root.mkdir()
    sources = {
        'lifecycle.py': '''from site_package_sdk import db
def prepare():
    db.execute("CREATE TABLE sample_state(id integer PRIMARY KEY, stage integer, setting integer, artifact bigint)")
def trial():
    pass
''',
        'router.py': '''import math
from site_package_sdk import db, http, archive, RateLimitDeferred, ProcessUrlResult
def select(url, function_name, kwargs):
    if function_name == "can_admit_url":
        return True
    assert function_name == "process_url"
    state = db.execute("SELECT * FROM sample_state WHERE id=1")["rows"]
    if not state:
        response = http.get("https://example.com/parent")
        artifact = archive.store_artifact(response.body)
        db.execute("INSERT INTO sample_state VALUES (1,1,0,:artifact)", {"artifact":artifact})
    try:
        response = http.get("https://example.com/child")
    except RateLimitDeferred as exc:
        return ProcessUrlResult.deferred("quota", retry_after_seconds=max(1, math.ceil(exc.retry_after_seconds)))
    archive.store_artifact(response.body)
    db.execute("UPDATE sample_state SET stage=2 WHERE id=1")
    return ProcessUrlResult.completed()
''',
        'frontend.py': '''from site_package_sdk import db, RenderResult
def read(*, path, query):
    return RenderResult.json(db.execute("SELECT stage,setting FROM sample_state WHERE id=1")["rows"][0])
def update(*, payload):
    db.execute("UPDATE sample_state SET setting=:value WHERE id=1", {"value":payload["value"]})
    return {"saved":True}
''',
        'frontend.json': json.dumps({'name':'sample-preview','static_root':'web'}),
        'web/index.html': '<!doctype html><html><head><title>Example</title><script defer src="__SITE_AI_FRONTEND_BASE__/app.js"></script></head><body><output id="setting"></output><button id="save" type="button">Save</button></body></html>',
        'web/app.js': '''const base="__SITE_AI_FRONTEND_BASE__/";
async function read(){const r=await fetch(base+"_read/state");document.querySelector("#setting").textContent=(await r.json()).setting;}
document.querySelector("#save").onclick=async()=>{await fetch(base+"_action",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({action:"update",payload:{value:7}})});await read();};read();''',
    }
    for name, content in sources.items():
        path=root/name;path.parent.mkdir(exist_ok=True,parents=True);path.write_text(content)
    return root
