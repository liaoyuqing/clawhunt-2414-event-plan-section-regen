#!/usr/bin/env python3
"""Verify every fenced code block in the delivery body is a verbatim file slice.

Each opening fence must be:
    (3 backticks)python relative/path.py:START-END
or  (4 backticks)markdown relative/path.md:START-END

The block content is compared byte-for-byte with the named line interval.
Python blocks are additionally written to a temporary file and py_compile'd.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

BT = chr(96)
OPEN_RE = re.compile(r'^(' + BT + r'{3,4})(python|markdown)[ \t]+([^\s:]+):(\d+)-(\d+)[ \t]*$')


def parse_blocks(body: str):
    lines = body.splitlines()
    blocks = []
    bad = 0
    i = 0
    while i < len(lines):
        line = lines[i]
        m = OPEN_RE.match(line)
        if not m:
            if line.startswith(BT * 3):
                bad += 1
            i += 1
            continue
        marker, lang, rel, start_s, end_s = m.groups()
        start, end = int(start_s), int(end_s)
        i += 1
        content = []
        closed = False
        while i < len(lines):
            if lines[i].rstrip() == marker:
                closed = True
                i += 1
                break
            content.append(lines[i])
            i += 1
        if not closed:
            bad += 1
            continue
        blocks.append({'lang': lang, 'path': rel, 'start': start, 'end': end, 'text': '\n'.join(content)})
    return blocks, bad


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--body', required=True, help='delivery markdown file')
    ap.add_argument('--repo', default=str(Path(__file__).resolve().parents[1]))
    args = ap.parse_args()

    root = Path(args.repo).resolve()
    body = Path(args.body).read_text(encoding='utf-8')
    blocks, bad = parse_blocks(body)

    exact = 0
    compile_ok = 0
    py_index = 0
    failures = []
    with tempfile.TemporaryDirectory(prefix='body-verbatim-') as td:
        for block in blocks:
            src_path = (root / block['path']).resolve()
            if root not in src_path.parents:
                failures.append('path escapes repo: ' + block['path'])
                continue
            lines = src_path.read_text(encoding='utf-8').splitlines()
            start, end = block['start'], block['end']
            if start < 1 or end < start or end > len(lines):
                failures.append('bad range: ' + block['path'] + ':' + str(start) + '-' + str(end))
                continue
            expected = '\n'.join(lines[start - 1:end])
            same = block['text'] == expected
            print('SLICE %s:%d-%d EXACT=%s' % (block['path'], start, end, same))
            if same:
                exact += 1
            else:
                failures.append('not verbatim: ' + block['path'] + ':' + str(start) + '-' + str(end))
            if block['lang'] == 'python':
                py_index += 1
                target = Path(td) / ('block%d.py' % py_index)
                target.write_text(block['text'], encoding='utf-8', newline='\n')
                proc = subprocess.run([sys.executable, '-m', 'py_compile', str(target)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                print('PY_COMPILE %d EXIT %d' % (py_index, proc.returncode))
                if proc.returncode == 0:
                    compile_ok += 1
                else:
                    sys.stderr.write(proc.stderr.decode('utf-8', 'replace'))
                    failures.append('py_compile failed: block %d' % py_index)

    print('SLICES=%d EXACT=%d NOT_IN_BODY=%d' % (len(blocks), exact, bad))
    print('PY_COMPILE_OK=%d/%d' % (compile_ok, py_index))
    for item in failures:
        print('FAIL ' + item)
    return 0 if (bad == 0 and exact == len(blocks) and compile_ok == py_index) else 1


if __name__ == '__main__':
    raise SystemExit(main())
