# 子 Schema 抽取工具：从 event_plan 主 Schema 抽出各 section 的子 Schema。
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

from app.ops.event_plan_schema import SECTIONS, extract_subschema, load_event_plan_schema, sub_schema_properties, subschema_for
from app.ops.section_validation import validate_section

ROOT = Path(__file__).resolve().parents[1]


def test_each_section_subschema_is_a_valid_standalone_schema():
    schema = load_event_plan_schema()
    for name in SECTIONS:
        sub = extract_subschema(schema, name)
        Draft202012Validator.check_schema(sub)
        assert sub['$id'].endswith('.' + name + '.json')


def test_subschema_properties_helper_lists_item_fields():
    assert sub_schema_properties('agenda') == {'start', 'end', 'title', 'purpose', 'format', 'owner_role'}
    assert sub_schema_properties('risks') == {'risk', 'likelihood', 'mitigation'}


def test_subschema_does_not_leak_other_sections():
    agenda = subschema_for('agenda')
    roles = subschema_for('roles')
    assert agenda['type'] == 'array'
    assert roles['type'] == 'array'
    assert 'roles' not in json.dumps(agenda)
    assert 'agenda' not in json.dumps(roles)
    assert 'promotion_plan' not in json.dumps(agenda)
    assert 'risks' not in json.dumps(roles)


def test_subschema_keeps_refs_and_carries_needed_defs():
    sub = subschema_for('agenda')
    assert sub['items'] == {'$ref': '#/$defs/agenda_item'}
    assert 'agenda_item' in sub['$defs']
    assert 'risk_item' not in sub.get('$defs', {})


def test_validation_error_reports_json_pointer():
    sub = subschema_for('agenda')
    bad = [{'start': '9:00', 'end': '10:00', 'title': 'x', 'format': '开场', 'owner_role': '主持人'}]
    errors = validate_section(sub, bad)
    assert errors
    paths = [e['path'] for e in errors]
    assert any(p.startswith('/0') for p in paths), paths
    items_paths = [e['items_path'] for e in errors]
    assert any(p.startswith('/items/0') for p in items_paths), items_paths


def test_cli_tool_lists_and_exports_subschemas(tmp_path):
    listed = subprocess.run(
        [sys.executable, str(ROOT / 'tools' / 'extract_subschema.py'), '--list'],
        capture_output=True,
        text=True,
        encoding='utf-8',
        cwd=str(ROOT),
        check=False,
    )
    assert listed.returncode == 0, listed.stderr
    for name in SECTIONS:
        assert name in listed.stdout

    export = subprocess.run(
        [sys.executable, str(ROOT / 'tools' / 'extract_subschema.py'), '--all', '--out', str(tmp_path)],
        capture_output=True,
        text=True,
        encoding='utf-8',
        cwd=str(ROOT),
        check=False,
    )
    assert export.returncode == 0, export.stderr
    for name in SECTIONS:
        target = tmp_path / (name + '.json')
        assert target.is_file()
        with open(target, 'r', encoding='utf-8') as fh:
            Draft202012Validator.check_schema(json.load(fh))
