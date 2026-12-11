# 存量归一：非 canonical 的重写并打印 NORMALIZED，已 canonical 的打印 SKIPPED；重复执行幂等。
from __future__ import annotations

import json

from app.models import OpsEventPlanDraft
from app.ops.canonical import canonical_text
from tests.conftest import seed_draft
from tests.fixtures import SAMPLE_CONTENT
from tools.normalize_existing import normalize_existing


def test_normalize_existing_is_idempotent(db, capsys):
    pretty = json.dumps(SAMPLE_CONTENT, ensure_ascii=False)
    raw = seed_draft(db, content_text=pretty)
    normalize_existing(db)
    assert 'NORMALIZED ' + str(raw.id) in capsys.readouterr().out
    db.expire_all()
    assert db.get(OpsEventPlanDraft, raw.id).content_text == canonical_text(SAMPLE_CONTENT)
    normalize_existing(db)
    second_out = capsys.readouterr().out
    assert 'SKIPPED ' + str(raw.id) in second_out
    assert 'NORMALIZED ' + str(raw.id) not in second_out
