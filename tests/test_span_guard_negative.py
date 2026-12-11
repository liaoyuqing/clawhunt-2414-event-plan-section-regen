# AC1 判据的反例：assert_same_bytes_outside_span 必须能红，不是恒真式。
#
# 前三条构造「外围字节被动了」的拼接结果，必须断言失败；
# 第四条构造「只有目标章节长度变了」的结果，必须通过——证明判据既严格又不误报。
from __future__ import annotations

import json

import pytest

from app.ops.canonical import canonical_text
from app.ops.json_spans import top_level_spans
from app.ops.splice import raw_section_slice, splice_raw_text
from tests.fixtures import SAMPLE_CONTENT
from tests.test_other_sections_identical import agenda_variant, assert_same_bytes_outside_span

LONGER_AGENDA = agenda_variant('longer')
SHORTER_AGENDA = agenda_variant('shorter')

SOURCE_TEXT = canonical_text(SAMPLE_CONTENT)
SOURCE = SOURCE_TEXT.encode('utf-8')


def spliced(value) -> bytes:
    return splice_raw_text(SOURCE, 'agenda', value).encode('utf-8')


def test_one_byte_changed_outside_target_fails() -> None:
    '''反例①：目标区间之外改 1 个字节，判据必须失败。'''
    after = bytearray(spliced(LONGER_AGENDA))
    head_len = top_level_spans(SOURCE_TEXT)['agenda'][0]
    assert 1 < head_len, '目标区间之前必须有字节可改'
    after[1] ^= 0x01
    with pytest.raises(AssertionError) as exc:
        assert_same_bytes_outside_span(SOURCE, bytes(after), 'agenda')
    assert '前缀' in str(exc.value)
    assert 'head=' in str(exc.value) and 'tail=' in str(exc.value)


def test_head_truncated_by_one_byte_fails() -> None:
    '''反例②：把 head 截短 1 字节，判据必须失败。'''
    after = spliced(LONGER_AGENDA)[1:]
    with pytest.raises(AssertionError) as exc:
        assert_same_bytes_outside_span(SOURCE, after, 'agenda')
    assert '前缀' in str(exc.value)


def test_tail_truncated_by_one_byte_fails() -> None:
    '''反例③：把 tail 截短 1 字节，判据必须失败。'''
    after = spliced(LONGER_AGENDA)[:-1]
    with pytest.raises(AssertionError) as exc:
        assert_same_bytes_outside_span(SOURCE, after, 'agenda')
    assert '后缀' in str(exc.value)


@pytest.mark.parametrize('value', [LONGER_AGENDA, SHORTER_AGENDA], ids=['longer', 'shorter'])
def test_target_length_change_passes(value) -> None:
    '''反例④（正例）：目标章节变长/变短、外围不动，判据必须通过。'''
    after = spliced(value)
    assert len(after) != len(SOURCE), '目标章节长度必须确实变了'
    assert raw_section_slice(after, 'agenda') != raw_section_slice(SOURCE, 'agenda')
    middle = assert_same_bytes_outside_span(SOURCE, after, 'agenda')
    assert json.loads(middle.decode('utf-8')) == value
