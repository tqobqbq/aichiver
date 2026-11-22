"""Authoring parser diagnostics explain source repairs without replacing a browser."""
import json
import os
from pathlib import Path
import subprocess
import sys

from aichiver.authoring.sdk_reference import sdk_reference
from aichiver.authoring.testing import frontend_diagnostics


def candidate(tmp_path, source):
    root = tmp_path / 'candidate'
    (root / 'web').mkdir(parents=True)
    (root / 'frontend.json').write_text(json.dumps({'name':'example','static_root':'web'}))
    (root / 'web/index.html').write_text(source)
    (root / 'router.py').write_text('raise RuntimeError("checker imported candidate code")\n')
    (root / 'lifecycle.py').write_text('raise RuntimeError("checker imported candidate code")\n')
    (root / 'SITE_NOTES.md').write_text('# Example\n')
    return root


def test_parser_reports_recovered_markup_without_editing_or_importing(tmp_path):
    source='<select><option value="a">First</option value="b">Second</option></select>'
    root=candidate(tmp_path, source)
    result=frontend_diagnostics(root)
    assert 'attributes-in-end-tag' in {x['code'] for x in result}
    assert all(x['file']=='web/index.html' and x['line']==1 and x['column']>0 for x in result)
    assert (root/'web/index.html').read_text()==source


def test_fragments_and_raw_script_text_do_not_create_diagnostics(tmp_path):
    root=candidate(tmp_path, '<p>Fragment</p><script>const sample="<select></option value=b>";</script>')
    assert frontend_diagnostics(root)==[]


def test_structure_tool_surfaces_diagnostics_as_evidence_not_a_new_gate(tmp_path):
    root=candidate(tmp_path,'<select><option>One</option value=b>Two</option></select>')
    repository=Path(__file__).resolve().parents[3]
    completed=subprocess.run([sys.executable,str(repository/'scripts/site_ai_authoring_candidate_tool.py')],
        env={**os.environ,'AICHIVER_CANDIDATE_ROOT':str(root),'AICHIVER_TARGET_PACKAGE_ID':'1',
             'PYTHONDONTWRITEBYTECODE':'1'},text=True,capture_output=True,check=True)
    payload=json.loads(completed.stdout)
    assert payload['status']=='ok' and payload['validation_scope']=='structure'
    assert any(x['code']=='attributes-in-end-tag' for x in payload['frontend_diagnostics'])
    reference=sdk_reference('testing.frontend_diagnostics')
    assert list(reference['interfaces'])==['testing.frontend_diagnostics']
    assert 'Dynamic markup' in reference['details']['testing.frontend_diagnostics']
