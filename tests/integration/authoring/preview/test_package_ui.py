"""Small real publication/consumer checks for the reusable package UI."""

import httpx
from playwright.sync_api import expect, sync_playwright

from aichiver.authoring.testing import sandbox
from aichiver.package_ui import initialize


def candidate(root):
    root.mkdir()
    initialize(root, name="shared-ui")
    (root / "lifecycle.py").write_text('''from site_package_sdk import db
def prepare():
    db.execute("CREATE TABLE IF NOT EXISTS ui_settings(id integer PRIMARY KEY, value jsonb)")
    db.execute('INSERT INTO ui_settings VALUES(1,CAST(:v AS jsonb)) ON CONFLICT DO NOTHING',
               {'v':'{"interval":6,"enabled":false,"terms":["alpha"],"mode":"all"}'})
def trial(): pass
''')
    (root / "router.py").write_text('''from site_package_sdk import ProcessUrlResult
def select(url,function_name,kwargs):
    return True if function_name=='can_admit_url' else ProcessUrlResult.completed()
''')
    (root / "frontend.py").write_text('''from pathlib import Path
import json
from site_package_sdk import FrontendActionResult, RenderResult
from site_package_sdk.aio import db
from aichiver.package_ui import Frontend, HomePage, SettingsPage, Field, Link

async def values():
    return await db.scalar('SELECT value FROM ui_settings WHERE id=1')
async def overview():
    value=await values()
    return {'summary':'Local <archive>', 'metrics':[{'label':'Interval','value':value['interval']}],
            'actions':[{'label':'Request work','action':'request_work'}]}
ui=Frontend(root=Path(__file__).parent,title='Example archive',home=HomePage(overview),
    settings=SettingsPage(fields=[Field('interval','Interval','integer',minimum=1,maximum=24),
        Field('enabled','Enabled','boolean',required=True), Field('terms','Terms','lines',required=True),
        Field('mode','Mode','select',options=[{'value':'all','label':'All'},{'value':'new','label':'New'}])],
        load=values,save_action='save_settings',description='Applied to the next task.'),
    links=[Link('Reader','reader.html')])
async def read(*,path,query):
    response=await ui.read(path=path,query=query)
    if response is not None:return response
    if path=='custom':return RenderResult.json({'text':'Custom reader'})
    return RenderResult.empty(status_code=404)
async def save_settings(*,payload):
    try:value=ui.validate_settings(payload)
    except ValueError as e:return FrontendActionResult({'error':str(e)},400)
    await db.execute('UPDATE ui_settings SET value=CAST(:v AS jsonb) WHERE id=1',{'v':json.dumps(value)})
    return {'message':'Saved for the next task.'}
async def request_work(*,payload):return {'message':'Work registered; not yet collected.'}
''')
    (root / "OPERATIONS.md").write_text("# Operations\nprocess_url handles supplied URLs.\nperiodic.collect runs due work.\n<script>window.injected=true</script>\n")
    (root / "web/reader.html").write_text('''<!doctype html><meta charset="utf-8"><title>Reader</title>
<script type="module" src="reader.js"></script><p id="text"></p><a href="./#home">Back</a>''')
    (root / "web/reader.js").write_text("import {read} from './ui.js';document.querySelector('#text').textContent=(await read('custom')).text;")
    return root


def test_real_publication_settings_operations_and_custom_page(tmp_path):
    root = candidate(tmp_path / "candidate")
    with sandbox(apexes={1: "example.com"}, candidate=root, package_id=1) as test:
        errors, external = [], []
        with test.frontend() as url, sync_playwright() as pw:
            assert httpx.get(url.replace('127.0.0.1', '[::1]'), follow_redirects=True, trust_env=False).status_code == 200
            browser = pw.chromium.launch(headless=True, args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda request: external.append(request.url) if not request.url.startswith(url.split('/frontend/')[0]) else None)
            page.goto(url)
            expect(page.get_by_role("heading", name="Example archive")).to_be_visible()
            expect(page.locator(".summary")).to_have_text("Local <archive>")
            page.get_by_role("button", name="Request work").click()
            expect(page.get_by_role("status")).to_have_text("Work registered; not yet collected.")
            page.get_by_role("link", name="Settings", exact=True).click()
            page.get_by_label("Interval", exact=True).fill("9")
            page.get_by_label("Terms", exact=True).fill("alpha\nbeta")
            page.get_by_label("Mode", exact=True).select_option("new")
            page.get_by_role("button", name="Save settings").click()
            expect(page.get_by_role("status")).to_have_text("Saved for the next task.")
            page.reload()
            expect(page.get_by_label("Interval", exact=True)).to_have_value("9")
            expect(page.get_by_label("Enabled", exact=True)).not_to_be_checked()
            expect(page.get_by_label("Terms", exact=True)).to_have_value("alpha\nbeta")
            page.get_by_role("link", name="Operations", exact=True).click()
            expect(page.locator(".operations")).to_contain_text("periodic.collect runs due work.")
            assert page.evaluate("window.injected === undefined")
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.get_by_role("link", name="Reader", exact=True).click()
            expect(page.locator("#text")).to_have_text("Custom reader")
            browser.close()
        assert not errors and not external
        test.restart()
        assert test.sql("SELECT value FROM ui_settings")[0]["value"] == {
            "interval": 9, "enabled": False, "terms": ["alpha", "beta"], "mode": "new"}
        result = test.call("frontend", "save_settings", {"payload": {"interval": -1}})
        assert result.status_code == 400
        assert test.sql("SELECT value->>'interval' AS value FROM ui_settings")[0]["value"] == "9"
