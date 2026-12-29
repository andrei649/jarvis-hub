"""Controller proofs for the gated Windows OCR Job path; Mac fakes are not kernel proof."""
import asyncio
import json
import os
import shutil
import sys
import threading
import time
from io import BytesIO
from types import SimpleNamespace

import pytest


def _invoice_reading(scale=1, *, broken=False, missing=False, total='15,50', shift=0):
    rows = [
        ['Code', 'Item', 'Color', 'Qty', 'Price', 'Total'],
        ['K-4', 'Pens', 'Blue', '2', '2,25', '450' if broken else '4,50'],
        ['J-5', '' if missing else 'Pads', '', '1', '3,00', '3t00' if broken else '3,00'],
        ['T-6', 'Tape', '', '2', '4,00', '8,00'],
        ['', '', '', '', 'Total', '1530' if broken else total],
    ]
    lines = [{'text': value, 'x': col * 120 * scale, 'right': (col * 120 + 60) * scale,
              'y': (index * 42 + shift) * scale, 'h': 16 * scale}
             for col in range(6) for index, row in enumerate(rows) if (value := row[col])]
    return {'text': ' '.join(line['text'] for line in lines), 'lines': lines, 'width': 760 * scale}


def test_winrt_fills_only_a_twice_read_discount_on_the_same_balanced_row():
    from agents.core.workspace.extract import _winrt_row_text

    def page(scale, discount='', name='Labels', qty='-2', heading='Discount'):
        rows = [['Item', 'Qty', 'Price', heading, 'Amount'],
                ['Paper', '4', '12.50', '0.00', '50.00'],
                ['Trays', '3', '15.20', '2.60', '43.00'],
                [name, qty, '3.25', discount, '-6.50'],
                ['Binder', '', '7.00', '0.00', '-7.00']]
        lines = [{'text': value, 'x': x*120*scale, 'right': (x*120+60)*scale, 'y': y*42*scale, 'h': 16*scale}
                 for y, row in enumerate(rows) for x, value in enumerate(row) if value]
        return json.dumps({'text': ' '.join(c['text'] for c in lines), 'lines': lines, 'width': 620*scale})

    source = page(2)
    original = _winrt_row_text(source)
    fixed = _winrt_row_text(source, lambda scale: page(scale, '0.00'))
    assert '| Labels | -2 | 3.25 | 0.00 | -6.50 |' in fixed
    assert '| Binder | [quantity not read] | 7.00 | 0.00 | -7.00 |' in fixed
    for change in ({'discount': '1.00'}, {'discount': '0,00'}, {'name': 'Other'},
                   {'qty': '2'}, {'heading': 'Tax'}):
        assert _winrt_row_text(source, lambda scale, c=change: page(scale, **({'discount': '0.00'} | c))) == original
    assert _winrt_row_text(source, lambda scale: page(scale, '0.00' if scale > 1 else '')) == original


def test_winrt_replaces_malformed_discount_only_from_matching_printed_rows():
    from agents.core.workspace.extract import _winrt_row_text

    def page(scale, discount='4100', amount='30,00'):
        rows = [['Item', 'Qty', 'Price', 'Discount', 'Amount'],
                ['Paper rolls', '4', '12,50', '0,00', '50,00'],
                ['Desk trays', '3', '15,20', '2,60', '43,00'],
                ['Blue folders', '8', '4,25', discount, amount]]
        lines = [{'text': value, 'x': x * 120 * scale, 'right': (x * 120 + 60) * scale,
                  'y': y * 42 * scale, 'h': 16 * scale}
                 for y, row in enumerate(rows) for x, value in enumerate(row)]
        return json.dumps({'text': ' '.join(c['text'] for c in lines),
                           'lines': lines, 'width': 620 * scale})

    source = page(2)
    original = _winrt_row_text(source)
    assert 'Blue folders 8 4,25 4,00 30,00' in _winrt_row_text(
        source, lambda scale: page(scale, '4,00'))
    readings = iter([page(1.125, '4,00'), page(1, '4,10')])
    assert _winrt_row_text(source, lambda _: next(readings)) == original
    assert _winrt_row_text(source, lambda scale: page(scale, '4,00', '30,10')) == original
    assert _winrt_row_text(page(2, '4,10'), lambda scale: page(scale, '4,00')) == _winrt_row_text(page(2, '4,10'))


def test_winrt_two_smaller_readings_recover_printed_decimals_and_total():
    from agents.core.workspace.extract import _winrt_row_text

    text = _winrt_row_text(json.dumps(_invoice_reading(2, broken=True)),
                           lambda scale: json.dumps(_invoice_reading(scale)))
    assert '| K-4 | Pens | Blue | 2 | 2,25 | 4,50 |' in text
    assert '| J-5 | Pads | | 1 | 3,00 | 3,00 |' in text
    assert text.endswith('Total\n15,50')


def test_winrt_retry_can_align_a_missing_quantity_heading_without_inventing_digits():
    from agents.core.workspace.extract import _winrt_row_text

    original = json.dumps(_invoice_reading(2, broken=True))

    def retry(scale, shift=0):
        page = _invoice_reading(scale)
        page['lines'] = [c for c in page['lines'] if c['text'] != 'Qty']
        for cell in page['lines']:
            if cell['x'] == 360 * scale:
                cell['x'] += shift
                cell['right'] += shift
        page['text'] = ' '.join(c['text'] for c in page['lines'])
        return json.dumps(page)

    assert '| 4,50 |' in _winrt_row_text(original, retry)
    assert _winrt_row_text(original, lambda s: retry(s, 75)) == _winrt_row_text(original)


def test_winrt_missing_word_needs_matching_print_in_the_same_cell():
    from agents.core.workspace.extract import _winrt_row_text

    original = json.dumps(_invoice_reading(2, missing=True))
    text = _winrt_row_text(original, lambda scale: json.dumps(_invoice_reading(scale)))
    assert '| J-5 | Pads | | 1 | 3,00 | 3,00 |' in text
    for change in ({'missing': True}, {'shift': 42}):
        readings = iter([_invoice_reading(1.125), _invoice_reading(1.375, **change)])
        assert _winrt_row_text(original, lambda _, it=readings: json.dumps(next(it))) == _winrt_row_text(original)


def test_winrt_never_invents_a_decimal_or_total_and_keeps_existing_punctuation():
    from agents.core.workspace.extract import _winrt_row_text

    original = json.dumps(_invoice_reading(2, broken=True))
    first = _invoice_reading(1.125, total='16,00')
    second = _invoice_reading(1, total='16,00')
    readings = iter([first, second])
    text = _winrt_row_text(original, lambda _: json.dumps(next(readings)))
    assert text.endswith('Total\n1530')  # Both retries disagree with the sum. Never synthesize it.
    assert '| 4,50 |' in text
    for wrong in ('4.50', '4,51', '-4,50', '450'):
        readings = iter([json.dumps(_invoice_reading(1.125)), json.dumps(_invoice_reading()).replace('4,50', wrong)])
        text = _winrt_row_text(original, lambda _, it=readings: next(it))
        assert '| 450 |' in text
    printed = original.replace('450', '45,0')
    assert '| 45,0 |' in _winrt_row_text(printed, lambda s: json.dumps(_invoice_reading(s)))


def test_winrt_incomplete_boxes_or_failed_optional_pass_preserve_first_reading():
    from agents.core.workspace.extract import _winrt_row_text

    reading = _invoice_reading(broken=True)
    original = json.dumps(reading)

    def expired(_):
        raise TimeoutError('optional pass ran out of time')

    assert _winrt_row_text(original, expired) == _winrt_row_text(original)
    reading['text'] = reading['text'].replace('450', '4,50')
    assert _winrt_row_text(json.dumps(reading), expired) == reading['text']


def test_winrt_single_missing_code_keeps_other_columns_aligned():
    from agents.core.workspace.extract import _winrt_row_text

    page = _invoice_reading()
    page['lines'] = [c for c in page['lines'] if c['text'] != 'J-5']
    page['text'] = ' '.join(c['text'] for c in page['lines'])
    assert '| | Pads | | 1 | 3,00 | 3,00 |' in _winrt_row_text(json.dumps(page))
    page['lines'] = [c for c in page['lines'] if c['text'] != 'T-6']
    page['text'] = ' '.join(c['text'] for c in page['lines'])
    assert _winrt_row_text(json.dumps(page)) == page['text']


def test_winrt_retries_only_plausible_invoices_and_rejects_unrelated_totals():
    from agents.core.workspace.extract import _winrt_row_text

    original = json.dumps(_invoice_reading(2, broken=True))
    unrelated = original.replace('1530', '901742')
    assert _winrt_row_text(unrelated, lambda s: json.dumps(_invoice_reading(s))).endswith('901742')
    non_invoice = original.replace('"2"', '"Blue"').replace('Qty 2 1 2', 'Qty Blue 1 Blue')
    _winrt_row_text(non_invoice, lambda _: pytest.fail('no quantity column'))
    page = _invoice_reading(2)
    page['lines'] = [c for c in page['lines'] if c['x'] != 480]
    page['text'] = ' '.join(c['text'] for c in page['lines'])
    complete = json.dumps(page)
    _winrt_row_text(complete, lambda _: pytest.fail('no missing product or damaged amount'))


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows WinRT launcher')
def test_winrt_optional_reads_share_one_document_budget(monkeypatch):
    from agents.core.workspace import extract, win_job_process

    monkeypatch.setattr(win_job_process, 'in_owned_child', lambda: True)
    now = [0.0]
    scales = []

    def run(command, *, timeout, **kwargs):
        scale = float(command[-2])
        scales.append(scale)
        if scale != 2:
            now[0] += min(5, timeout)
            if timeout < 5:
                raise extract.subprocess.TimeoutExpired(command, timeout)
        return SimpleNamespace(returncode=0, stdout=json.dumps(_invoice_reading(scale, broken=scale == 2)))

    monkeypatch.setattr(extract, 'time', SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(extract.subprocess, 'run', run)
    read = extract._winrt_ocr_engine()
    assert '| 4,50 |' in read(b'fixture', 0, 20)
    assert '| 450 |' in read(b'fixture', 1, 20)
    assert scales == [2, 1.125, 1.0, 2]


def test_wrapped_descriptions_stay_with_their_amounts_only_when_repeated_and_aligned():
    from agents.core.workspace.extract import _winrt_row_text

    cells = [
        ("Code", 10, 10), ("A1", 10, 80), ("B2", 10, 200),
        ("Description", 160, 10), ("Copy paper", 160, 80), ("for daily use", 160, 110),
        ("Black clips", 160, 200), ("assorted sizes", 160, 230),
        ("Qty", 430, 10), ("2", 430, 80), ("3", 430, 200),
        ("Amount", 570, 10), ("5.00", 570, 80), ("7.50", 570, 200),
        ("End", 10, 310),
    ]

    def read(**change):
        lines = [{"text": text, "x": x, "right": x + 8 * len(text), "y": y, "h": 18}
                 for text, x, y in cells]
        lines[5].update(change)
        original = " ".join(c["text"] for c in lines)
        return original, _winrt_row_text(json.dumps({"text": original, "lines": lines}))

    assert read()[1] == ("Code Description Qty Amount\nA1 Copy paper for daily use 2 5.00\n"
                         "B2 Black clips assorted sizes 3 7.50\nEnd")
    for change in ({"right": 450}, {"x": 215}, {"y": 157}, {"text": "11.50"}):
        original, result = read(**change)
        assert result == original

    # A lone annotation must not destroy an already readable table.
    cells.pop(5)
    assert read()[1] == ("Code Description Qty Amount\nA1 Copy paper 2 5.00\n"
                         "B2 Black clips 3 7.50\nassorted sizes\nEnd")


def test_winrt_aligned_invoice_keeps_each_recognized_cell_in_its_row():
    from agents.core.workspace.extract import _winrt_row_text

    lines = [
        ('Invoice', 20, 10),
        ('SKU', 20, 100), ('A-1', 20, 150), ('B-2', 20, 200), ('C-3', 20, 250),
        ('Item', 140, 100), ('Alpha', 140, 150), ('Beta', 140, 200), ('Gamma', 140, 250),
        ('Qty', 320, 100), ('2', 320, 150), ('3', 320, 200), ('4', 320, 250),
        ('Amount', 410, 100), ('2,35', 410, 150), ('??,??', 410, 200), ('7,40', 410, 250),
        ('End', 20, 310),
    ]
    payload = {'text': ' '.join(text for text, _, _ in lines),
               'lines': [{'text': text, 'x': x, 'y': y, 'h': 16}
                         for text, x, y in lines]}

    assert _winrt_row_text(json.dumps(payload)) == (
        'Invoice\nSKU Item Qty Amount\nA-1 Alpha 2 2,35\n'
        'B-2 Beta 3 ??,??\nC-3 Gamma 4 7,40\nEnd')


def test_winrt_compact_grouped_rows_keep_right_aligned_amounts_and_blank_cells():
    from agents.core.workspace.extract import _winrt_row_text

    # WinRT reads down columns. The quantity and total align on the right.
    cells = [
        ('Item', 10, 56, 0), ('East', 10, 53, 28), ('Paper', 10, 58, 56),
        ('Pen', 10, 45, 84), ('West', 10, 55, 112), ('Labels', 10, 69, 140),
        ('End', 10, 44, 190),
        ('Color', 110, 160, 0), ('Blue', 110, 150, 56), ('Red', 110, 143, 140),
        ('Quantity', 210, 290, 0), ('12', 270, 290, 56), ('3', 280, 290, 84),
        ('6', 280, 290, 140),
        ('Amount', 355, 420, 0), ('28.20', 376, 420, 56), ('59.70', 376, 420, 84),
        ('25.50', 376, 420, 140),
    ]
    lines = [{'text': text, 'x': x, 'right': right, 'y': y, 'h': 17} for text, x, right, y in cells]
    payload = {'text': ' '.join(line['text'] for line in lines), 'lines': lines}
    assert _winrt_row_text(json.dumps(payload)) == (
        '| Item | Color | Quantity | Amount |\nEast\n| Paper | Blue | 12 | 28.20 |\n'
        '| Pen | | 3 | 59.70 |\nWest\n| Labels | Red | 6 | 25.50 |\nEnd')


def test_winrt_uncertain_column_positions_preserve_engine_text():
    from agents.core.workspace.extract import _winrt_row_text

    lines = [{'text': text, 'x': x, 'right': x + 30, 'y': y * 40, 'h': 16}
             for x, values in [(10, ['Product', 'Paper', 'Pen']),
                               (140, ['Quantity', '12', '3']),
                               (300, ['Total', '28.20', '59.70'])]
             for y, text in enumerate(values)]
    payload = {'text': ' '.join(line['text'] for line in lines), 'lines': lines}
    assert _winrt_row_text(json.dumps(payload)) != payload['text']
    lines[-1]['right'] = None
    assert _winrt_row_text(json.dumps(payload)) == payload['text']
    # A wide OCR box spanning two columns has no unique assignment.
    lines[-1]['right'] = 330
    lines[4]['right'] = 330
    assert _winrt_row_text(json.dumps(payload)) == payload['text']


def test_winrt_neighboring_tables_with_different_columns_remain_independent():
    from agents.core.workspace.extract import _winrt_row_text

    def table(offset, spacing):
        return [{'text': text, 'x': 10 + col * spacing, 'y': offset + row * 40, 'h': 16}
                for col, values in enumerate([['Item', 'Pen', 'Pad'], ['Units', '2', '3'],
                                              ['Cost', '10', '15']])
                for row, text in enumerate(values)]

    lines = table(0, 100) + [{'text': 'Second order', 'x': 10, 'y': 120, 'h': 16}] + table(160, 180)
    payload = {'text': ' '.join(line['text'] for line in lines), 'lines': lines}
    expected = 'Item Units Cost\nPen 2 10\nPad 3 15'
    assert _winrt_row_text(json.dumps(payload)) == f'{expected}\nSecond order\n{expected}'


def test_winrt_two_column_article_keeps_original_reading_order():
    from agents.core.workspace.extract import _winrt_row_text

    lines = [(f'Left sentence {i}', 20, i * 40) for i in range(5)] + [
        (f'Right sentence {i}', 300, i * 40) for i in range(5)]
    original = '\n'.join(text for text, _, _ in lines)
    payload = {'text': original,
               'lines': [{'text': text, 'x': x, 'y': y, 'h': 18}
                         for text, x, y in lines]}

    assert _winrt_row_text(json.dumps(payload)) == original


def test_winrt_three_column_prose_and_missing_boxes_keep_original_order():
    from agents.core.workspace.extract import _winrt_row_text

    lines = [(f'Paragraph {col} part {row}', col * 250, row * 50)
             for col in range(3) for row in range(3)]
    original = '\n'.join(text for text, _, _ in lines)
    payload = {'text': original,
               'lines': [{'text': text, 'x': x, 'y': y, 'h': 16}
                         for text, x, y in lines]}
    assert _winrt_row_text(json.dumps(payload)) == original
    payload['lines'][0].pop('h')
    assert _winrt_row_text(json.dumps(payload)) == original


def test_win_command_line_is_exact_and_rejects_nul_before_serialization():
    import subprocess

    from agents.core.workspace.win_job_process import _validated_command_line

    command = ['C:\\Python\\python.exe', '-c', 'print("hello world")']
    cwd = 'C:\\scratch'
    env = {'TEST_ONLY': 'value'}
    assert _validated_command_line(command, cwd, env) == subprocess.list2cmdline(command)
    for bad_command, bad_cwd, bad_env in (
        ([command[0], 'bad\0arg'], cwd, env),
        (command, 'C:\\bad\0dir', env),
        (command, cwd, {'BAD': 'value\0'}),
    ):
        with pytest.raises(OSError, match='invalid process environment'):
            _validated_command_line(bad_command, bad_cwd, bad_env)


def test_job_spawn_sets_limits_and_atomic_ownership_before_resume():
    from agents.core.workspace.win_job_process import OwnedJobProcess

    class FakeKernel:
        def __init__(self):
            self.events = []

        def create_job(self):
            self.events.append('job')
            return 'job'

        def set_limits(self, job, memory_limit):
            self.events.append(('limits', job, memory_limit))

        def create_stdio(self):
            self.events.append('stdio')
            return ('parent-in', 'child-in', 'parent-out', 'child-out', 'child-err')

        def mark_inheritance(self, child_handles, parent_handles, job):
            self.events.append(('inherit', child_handles, parent_handles, job))

        def create_process(self, command, cwd, env, *, job, stdio, inherit_handles,
                           suspended, breakaway):
            self.events.append(('create', job, stdio, inherit_handles, suspended, breakaway))
            return 'process', 'thread'

        def is_process_in_job(self, process, job):
            self.events.append(('owned', process, job))
            return True

        def resume_thread(self, thread):
            self.events.append(('resume', thread))

        def close_handle(self, handle):
            self.events.append(('close', handle))

    api = FakeKernel()
    owner = OwnedJobProcess.spawn(['worker'], cwd='C:\\scratch', env={},
                                  memory_limit=512 * 1024 * 1024, api=api)
    assert owner.job == 'job' and owner.process_handle == 'process'
    assert api.events[:6] == [
        'job', ('limits', 'job', 512 * 1024 * 1024), 'stdio',
        ('inherit', ('child-in', 'child-out', 'child-err'),
         ('parent-in', 'parent-out'), 'job'),
        ('create', 'job', ('child-in', 'child-out', 'child-err'),
         ('child-in', 'child-out', 'child-err'), True, False),
        ('owned', 'process', 'job'),
    ]
    assert api.events[6] == ('resume', 'thread')


def test_unsupported_atomic_attribute_refuses_without_resuming_or_leaking_handles():
    from agents.core.workspace.win_job_process import OwnedJobProcess

    class NoAttribute:
        def __init__(self):
            self.events = []

        def create_job(self):
            return 'job'

        def set_limits(self, job, ceiling):
            self.events.append('limits')

        def create_stdio(self):
            return ('pi', 'ci', 'po', 'co', 'ce')

        def mark_inheritance(self, child, parent, job):
            self.events.append(('inherit', child, parent, job))

        def create_process(self, *_args, **_kwargs):
            self.events.append('atomic-attribute-unavailable')
            raise OSError('PROC_THREAD_ATTRIBUTE_JOB_LIST unavailable')

        def close_handle(self, handle):
            self.events.append(('close', handle))

    api = NoAttribute()
    with pytest.raises(OSError, match='JOB_LIST unavailable'):
        OwnedJobProcess.spawn(['worker'], cwd='C:\\scratch', env={},
                              memory_limit=512, api=api)
    assert api.events[:2] == ['limits', ('inherit', ('ci', 'co', 'ce'), ('pi', 'po'), 'job')]
    assert {event[1] for event in api.events if isinstance(event, tuple) and event[0] == 'close'} == {
        'pi', 'ci', 'po', 'co', 'ce', 'job'}


def test_partial_stdio_close_does_not_close_reused_foreign_handle():
    from agents.core.workspace.win_job_process import OwnedJobProcess

    class ReuseAfterClose:
        def __init__(self):
            self.closed = []
            self.co_failed = False

        def create_job(self):
            return 'job'

        def set_limits(self, *_args):
            pass

        def create_stdio(self):
            return ('pi', 'ci', 'po', 'co', 'ce')

        def mark_inheritance(self, *_args):
            pass

        def create_process(self, *_args, **_kwargs):
            return 'process', 'thread'

        def is_process_in_job(self, *_args):
            return True

        def resume_thread(self, *_args):
            pass

        def terminate_job(self, *_args):
            pass

        def wait_process(self, *_args):
            return True

        def active_processes(self, *_args):
            return 0

        def close_handle(self, handle):
            if handle == 'ci' and 'ci' in self.closed:
                raise AssertionError('unrelated handle reused ci value was closed')
            if handle == 'co' and not self.co_failed:
                self.co_failed = True
                raise OSError('synthetic partial child close failure')
            self.closed.append(handle)

    api = ReuseAfterClose()
    with pytest.raises(OSError, match='partial child close failure'):
        OwnedJobProcess.spawn(['worker'], cwd='C:\\scratch', env={},
                              memory_limit=512, api=api)
    assert api.closed.count('ci') == 1
    assert set(api.closed) == {'ci', 'co', 'ce', 'pi', 'po', 'process', 'thread', 'job'}


class _PersistentCloseFailure:
    def __init__(self, *, failed_handle):
        self.failed_handle = failed_handle
        self.closed = []
        self.co_attempts = 0

    def create_job(self):
        return 'job'

    def set_limits(self, *_args):
        pass

    def create_stdio(self):
        return ('pi', 'ci', 'po', 'co', 'ce')

    def mark_inheritance(self, *_args):
        pass

    def create_process(self, *_args, **_kwargs):
        return 'process', 'thread'

    def is_process_in_job(self, *_args):
        return True

    def resume_thread(self, *_args):
        pass

    def terminate_job(self, *_args):
        pass

    def wait_process(self, *_args):
        return True

    def active_processes(self, *_args):
        return 0

    def close_handle(self, handle):
        if handle == 'ci' and handle in self.closed:
            raise AssertionError('released ci value closed twice')
        if handle == 'co':
            self.co_attempts += 1
            if self.failed_handle == 'co' or self.co_attempts == 1:
                raise OSError('synthetic child close failure')
        if handle == self.failed_handle:
            raise OSError('persistent close failure')
        self.closed.append(handle)


@pytest.mark.parametrize(('failed_handle', 'retained'), [
    ('co', ('co',)), ('thread', ()),
])
def test_persistent_launch_close_failure_retains_only_uncertain_handles(
        failed_handle, retained):
    from agents.core.workspace.win_job_process import (
        _UNVERIFIED_OWNERS,
        JobCleanupUnverified,
        OwnedJobProcess,
    )

    api = _PersistentCloseFailure(failed_handle=failed_handle)
    before = len(_UNVERIFIED_OWNERS)
    try:
        with pytest.raises(JobCleanupUnverified):
            OwnedJobProcess.spawn(['worker'], cwd='C:\\scratch', env={},
                                  memory_limit=512, api=api)
        assert len(_UNVERIFIED_OWNERS) == before + 1
        saved_api, saved_job, saved_process, saved_thread, saved_stdio = _UNVERIFIED_OWNERS[-1]
        assert saved_api is api
        assert (saved_job, saved_process, saved_thread, saved_stdio) == (
            None, None, 'thread' if failed_handle == 'thread' else None, retained)
        assert api.closed.count('ci') == 1
        assert set(api.closed) == ({'ci', 'co', 'ce', 'pi', 'po', 'process', 'thread', 'job'}
                                   - {failed_handle})
    finally:
        del _UNVERIFIED_OWNERS[before:]


@pytest.mark.asyncio
async def test_termination_waits_for_grandchild_after_leader_exit():
    from agents.core.workspace.win_job_process import OwnedJobProcess

    class LateGrandchild:
        def __init__(self):
            self.events = []
            self.active = [2, 1, 0]

        def terminate_job(self, job):
            self.events.append('terminate')

        def active_processes(self, job):
            self.events.append('active')
            return self.active.pop(0)

        def wait_process(self, process, milliseconds):
            self.events.append('leader-reaped')
            return True

        def close_handle(self, handle):
            self.events.append(('close', handle))

    api = LateGrandchild()
    owner = OwnedJobProcess(api, 'job', 'process', 'thread', 'parent-in', 'parent-out')
    await owner.terminate_and_drain()
    assert owner.drained and api.events.count('active') == 3
    assert api.events[0] == 'terminate'
    assert api.events.index(('close', 'job')) > api.events.index('active')


class FakeOwner:
    def __init__(self, frames=()):
        self.frames = list(frames)
        self.read_block = asyncio.Event()
        self.cleanup_started = asyncio.Event()
        self.cleanup_release = asyncio.Event()
        self.cleanup_release.set()
        self.cleaned = False

    async def start_io(self):
        pass

    async def send(self, data):
        self.data = data

    async def read_line(self, buffer):
        if self.frames:
            return self.frames.pop(0)
        await self.read_block.wait()
        return None

    async def terminate_and_drain(self):
        self.cleanup_started.set()
        await self.cleanup_release.wait()
        self.cleaned = True


def _frame(**fields):
    return json.dumps(fields).encode()


@pytest.mark.asyncio
async def test_fake_controller_accepts_complete_pages_and_job_commit_only_after_drain(monkeypatch):
    from agents.core.workspace import extract_process

    owner = FakeOwner([
        _frame(event='page_start', page=1, page_count=1, deadline=time.monotonic() + 2),
        _frame(event='page_done', page=1, page_count=1),
        _frame(event='result', payload={'segments': [[1, 'generated OCR text']],
                                        'page_count': 1, 'limits': ['wall_time', 'job_commit', 'ocr']}),
    ])
    scratch = {}

    def spawn(kind, seconds, env, *, api):
        scratch['path'] = env['TMPDIR']
        assert kind == 'pdf' and seconds > 0 and os.path.isdir(env['TMPDIR'])
        return owner

    monkeypatch.setattr(extract_process, '_spawn_windows_owned', spawn)
    result = await extract_process._extract_windows_ocr(b'generated-pdf', 'pdf', timeout=3,
                                                        api=object())
    assert result.segments[0].text == 'generated OCR text'
    assert result.limits == ('wall_time', 'job_commit', 'ocr')
    assert owner.data == b'generated-pdf' and owner.cleaned
    assert not os.path.exists(scratch['path'])


@pytest.mark.asyncio
async def test_fake_page_clock_kills_native_hang_and_releases_after_drain(monkeypatch):
    from agents.core.workspace import extract, extract_process

    owner = FakeOwner([
        _frame(event='page_start', page=1, page_count=1, deadline=time.monotonic() + 0.03),
    ])
    monkeypatch.setattr(extract_process, '_spawn_windows_owned',
                        lambda *_args, **_kwargs: owner)
    with pytest.raises(extract.ExtractionError) as caught:
        await extract_process._extract_windows_ocr(b'pdf', 'pdf', timeout=2, api=object())
    assert caught.value.code == 'timeout' and caught.value.page_count == 1
    assert owner.cleaned


@pytest.mark.asyncio
@pytest.mark.parametrize(('raw_deadline', 'expected_code'), [
    ('later', 'timeout'), (float('nan'), 'invalid_file'),
    (float('inf'), 'invalid_file'), ('bad', 'invalid_file'),
])
async def test_parent_page_bound_rejects_delayed_or_nonfinite_child_frame(
        monkeypatch, raw_deadline, expected_code):
    from agents.core.workspace import extract, extract_process

    monkeypatch.setattr(extract, 'OCR_PAGE_TIMEOUT_SECONDS', 0.05)
    deadline = time.monotonic() + 2 if raw_deadline == 'later' else raw_deadline
    owner = FakeOwner([_frame(event='page_start', page=1, page_count=1,
                              deadline=deadline)])
    monkeypatch.setattr(extract_process, '_spawn_windows_owned',
                        lambda *_args, **_kwargs: owner)
    with pytest.raises(extract.ExtractionError) as caught:
        await extract_process._extract_windows_ocr(b'pdf', 'pdf', timeout=5.0,
                                                   api=object())
    assert caught.value.code == expected_code and owner.cleaned
    if expected_code == 'timeout':
        assert 'OCR page deadline' in str(caught.value)


@pytest.mark.asyncio
async def test_safe_unsupported_launch_releases_slot_and_scratch(monkeypatch):
    from agents.core.workspace import extract, extract_process

    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(extract_process, '_SLOTS', slots)
    scratch = {}

    def unsupported(kind, seconds, env, *, api):
        scratch['path'] = env['TMPDIR']
        raise OSError('atomic attribute unsupported before process creation')

    monkeypatch.setattr(extract_process, '_spawn_windows_owned', unsupported)
    with pytest.raises(extract.ExtractionError) as caught:
        await extract_process._extract_windows_ocr(b'pdf', 'pdf', timeout=2, api=object())
    assert caught.value.code == 'invalid_file'
    assert not os.path.exists(scratch['path']) and slots.acquire(blocking=False)
    slots.release()


@pytest.mark.asyncio
async def test_scratch_failure_before_job_launch_recovers_slot(monkeypatch):
    from agents.core.workspace import extract, extract_process

    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(extract_process, '_SLOTS', slots)

    def no_scratch(**_kwargs):
        raise OSError('scratch unavailable')

    monkeypatch.setattr(extract_process.tempfile, 'mkdtemp', no_scratch)
    monkeypatch.setattr(extract_process, '_spawn_windows_owned',
                        lambda *_args, **_kwargs: pytest.fail('Job launch after scratch failure'))
    with pytest.raises(extract.ExtractionError) as caught:
        await extract_process._extract_windows_ocr(b'pdf', 'pdf', timeout=1, api=object())
    assert caught.value.code == 'invalid_file'
    assert slots.acquire(blocking=False)
    slots.release()


@pytest.mark.asyncio
async def test_controller_retains_slot_and_scratch_for_uncertain_launch_handle(monkeypatch):
    from agents.core.workspace import extract, extract_process
    from agents.core.workspace.win_job_process import _UNVERIFIED_OWNERS

    api = _PersistentCloseFailure(failed_handle='co')
    slots = threading.BoundedSemaphore(1)
    scratch = {}
    before = len(_UNVERIFIED_OWNERS)
    real_spawn = extract_process._spawn_windows_owned
    monkeypatch.setattr(extract_process, '_SLOTS', slots)

    def capture(kind, seconds, env, *, api):
        scratch['path'] = env['TMPDIR']
        return real_spawn(kind, seconds, env, api=api)

    monkeypatch.setattr(extract_process, '_spawn_windows_owned', capture)
    try:
        with pytest.raises(extract.ExtractionError) as caught:
            await extract_process._extract_windows_ocr(b'pdf', 'pdf', timeout=1, api=api)
        assert caught.value.code == 'invalid_file'
        assert os.path.isdir(scratch['path']) and not slots.acquire(blocking=False)
        assert len(_UNVERIFIED_OWNERS) == before + 1
        assert _UNVERIFIED_OWNERS[-1][-1] == ('co',)
    finally:
        if 'path' in scratch and os.path.isdir(scratch['path']):
            shutil.rmtree(scratch['path'])
        slots.acquire(blocking=False)
        slots.release()
        del _UNVERIFIED_OWNERS[before:]


@pytest.mark.asyncio
async def test_unverified_active_job_retains_slot_and_scratch(monkeypatch):
    from agents.core.workspace import extract, extract_process
    from agents.core.workspace.win_job_process import JobCleanupUnverified

    class Undrained(FakeOwner):
        async def terminate_and_drain(self):
            raise JobCleanupUnverified('ActiveProcesses still nonzero')

    owner = Undrained()
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(extract_process, '_SLOTS', slots)
    scratch = {}

    def spawn(kind, seconds, env, *, api):
        scratch['path'] = env['TMPDIR']
        return owner

    monkeypatch.setattr(extract_process, '_spawn_windows_owned', spawn)
    with pytest.raises(extract.ExtractionError) as caught:
        await extract_process._extract_windows_ocr(b'pdf', 'pdf', timeout=5.0, api=object())
    assert caught.value.code == 'invalid_file'
    assert os.path.isdir(scratch['path']) and not slots.acquire(blocking=False)
    # The fake has no process. Reclaim only this test's synthetic resources.
    shutil.rmtree(scratch['path'])
    slots.release()


@pytest.mark.asyncio
async def test_repeated_cancellation_does_not_release_slot_or_scratch_early(monkeypatch):
    from agents.core.workspace import extract_process

    owner = FakeOwner()
    owner.cleanup_release.clear()
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(extract_process, '_SLOTS', slots)
    scratch = {}

    def spawn(kind, seconds, env, *, api):
        scratch['path'] = env['TMPDIR']
        return owner

    monkeypatch.setattr(extract_process, '_spawn_windows_owned', spawn)
    task = asyncio.create_task(extract_process._extract_windows_ocr(
        b'pdf', 'pdf', timeout=3, api=object()))
    for _ in range(100):
        if 'path' in scratch:
            break
        await asyncio.sleep(0.001)
    assert 'path' in scratch
    task.cancel()
    await asyncio.wait_for(owner.cleanup_started.wait(), 1)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done() and os.path.isdir(scratch['path'])
    assert not slots.acquire(blocking=False)
    owner.cleanup_release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 1)
    assert owner.cleaned and not os.path.exists(scratch['path'])
    assert slots.acquire(blocking=False)
    slots.release()


@pytest.mark.asyncio
async def test_cancel_during_launch_waits_for_late_job_owner_before_release(monkeypatch):
    from agents.core.workspace import extract_process

    owner = FakeOwner()
    started = threading.Event()
    allow_launch = threading.Event()
    slots = threading.BoundedSemaphore(1)
    scratch = {}
    monkeypatch.setattr(extract_process, '_SLOTS', slots)

    def spawn(kind, seconds, env, *, api):
        scratch['path'] = env['TMPDIR']
        started.set()
        assert allow_launch.wait(2)
        return owner

    monkeypatch.setattr(extract_process, '_spawn_windows_owned', spawn)
    task = asyncio.create_task(extract_process._extract_windows_ocr(
        b'pdf', 'pdf', timeout=3, api=object()))
    assert await asyncio.to_thread(started.wait, 1)
    task.cancel()
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done() and os.path.isdir(scratch['path'])
    assert not slots.acquire(blocking=False)
    allow_launch.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    assert owner.cleaned and not os.path.exists(scratch['path'])
    assert slots.acquire(blocking=False)
    slots.release()


@pytest.mark.asyncio
async def test_malformed_and_oversize_frames_refuse_before_success(monkeypatch):
    from agents.core.workspace import extract, extract_process, win_job_process

    monkeypatch.setattr(win_job_process, '_MAX_FRAME', 8)

    class ByteReader:
        async def read(self, size):
            return b'oversized-frame'

    owner = win_job_process.OwnedJobProcess(object(), 'job', 'proc', 'thread', None, None)
    owner.reader = ByteReader()
    with pytest.raises(OSError, match='output budget'):
        await owner.read_line(bytearray())

    malformed = FakeOwner([b'{bad-json'])
    monkeypatch.setattr(extract_process, '_spawn_windows_owned',
                        lambda *_args, **_kwargs: malformed)
    with pytest.raises(extract.ExtractionError) as caught:
        await extract_process._extract_windows_ocr(b'pdf', 'pdf', timeout=2, api=object())
    assert caught.value.code == 'invalid_file' and malformed.cleaned


def test_windows_child_scope_requires_real_job_claim_and_sync_stays_inert(monkeypatch):
    from pypdf import PdfReader

    from agents.core.workspace import extract, win_job_process
    from tests.fixtures.workspace import samples

    # Initialize the real parser before simulating Windows on a non-Windows host.
    blank_pdf = samples.build_blank_pdf(1)
    PdfReader(BytesIO(blank_pdf))

    host_platform = sys.platform
    monkeypatch.setattr(extract, 'sys', SimpleNamespace(platform='win32'))
    monkeypatch.setattr(win_job_process, 'sys', SimpleNamespace(platform='win32'))
    assert sys.platform == host_platform
    monkeypatch.setenv('NERVA_WORKSPACE_OCR', '1')
    monkeypatch.setenv('NERVA_WORKSPACE_KILLABLE_EXTRACTION', '1')
    monkeypatch.setattr(extract, '_ocr_engine', lambda: lambda *_: 'generated page text')
    assert extract._ocr_pdf(b'pdf', 1, extract._Guard(1, 100),
                            progress=lambda *_: None) is None
    assert win_job_process.claim_child('0' * 48) is None
    with win_job_process.child_scope(win_job_process._CHILD_PROOF):
        result = extract._ocr_pdf(b'pdf', 1, extract._Guard(1, 100),
                                  progress=lambda *_: None)
        assert result.segments[0].text == 'generated page text'
        with pytest.raises(extract.ExtractionError) as caught:
            extract.extract_bytes(blank_pdf, 'pdf')
        assert caught.value.code == 'no_text'
    assert sys.platform == host_platform


@pytest.mark.asyncio
async def test_closed_native_gate_keeps_windows_ocr_on_time_only_refusal(monkeypatch):
    from agents.core.workspace import extract, extract_process

    class LegacyChild:
        returncode = 0

        async def communicate(self, data):
            return b'{"error":"no_text","page_count":1}', b''

    async def launch(*command, **kwargs):
        assert '--owned-win-job-ocr' not in command
        assert kwargs['start_new_session'] is False
        return LegacyChild()

    async def reap(child):
        assert isinstance(child, LegacyChild)

    async def forbidden(*args, **kwargs):
        pytest.fail('closed production gate entered native Job OCR')

    host_platform = sys.platform
    monkeypatch.setattr(extract_process, 'sys',
                        SimpleNamespace(platform='win32', executable=sys.executable))
    assert sys.platform == host_platform
    monkeypatch.setattr(extract_process, '_WINDOWS_OCR_NATIVE_ACCEPTED', False)
    monkeypatch.setenv('NERVA_WORKSPACE_OCR', '1')
    monkeypatch.setenv('NERVA_WORKSPACE_KILLABLE_EXTRACTION', '1')
    monkeypatch.setattr(extract_process, '_extract_windows_ocr', forbidden)
    monkeypatch.setattr(extract_process.asyncio, 'create_subprocess_exec', launch)
    monkeypatch.setattr(extract_process, '_reap', reap)
    with pytest.raises(extract.ExtractionError) as caught:
        await extract_process.extract_in_child(b'generated-blank-pdf', 'pdf', timeout=2)
    assert caught.value.code == 'no_text'
    assert sys.platform == host_platform


@pytest.mark.skipif(sys.platform != 'win32', reason='requires native Windows Job and IOCP')
@pytest.mark.asyncio
async def test_native_windows_job_assignment_and_pipe_roundtrip():
    from agents.core.workspace.win_job_process import OwnedJobProcess

    script = ('import ctypes; import sys; from ctypes import wintypes; '
              'k=ctypes.WinDLL("kernel32",use_last_error=True); '
              'k.GetCurrentProcess.restype=wintypes.HANDLE; '
              'k.IsProcessInJob.argtypes=(wintypes.HANDLE,wintypes.HANDLE,ctypes.POINTER(wintypes.BOOL)); '
              'v=wintypes.BOOL(); '
              'assert k.IsProcessInJob(k.GetCurrentProcess(),None,ctypes.byref(v)); '
              'sys.stdout.write("owned\\n" if v.value else "unowned\\n")')
    owner = OwnedJobProcess.spawn([sys.executable, '-c', script], cwd=os.getcwd(),
                                  env=dict(os.environ), memory_limit=512 * 1024 * 1024)
    try:
        await owner.start_io()
        writer = asyncio.create_task(owner.send(b''))
        assert await asyncio.wait_for(owner.read_line(bytearray()), 3) == b'owned'
        await writer
    finally:
        await owner.terminate_and_drain()


@pytest.mark.skipif(sys.platform != 'win32', reason='requires native Windows Job commit limits')
@pytest.mark.asyncio
async def test_native_windows_process_commit_ceiling_refuses_large_allocation():
    from agents.core.workspace.win_job_process import OwnedJobProcess

    script = ('try:\n'
              ' x=bytearray(256*1024*1024)\n'
              ' print("ALLOCATED",flush=True)\n'
              'except MemoryError:\n'
              ' print("LIMITED",flush=True)\n')
    owner = OwnedJobProcess.spawn([sys.executable, '-c', script], cwd=os.getcwd(),
                                  env=dict(os.environ), memory_limit=64 * 1024 * 1024)
    try:
        await owner.start_io()
        writer = asyncio.create_task(owner.send(b''))
        line = await asyncio.wait_for(owner.read_line(bytearray()), 5)
        assert line == b'LIMITED'
        await writer
    finally:
        await owner.terminate_and_drain()
    assert owner.drained and owner.job is None


@pytest.mark.skipif(sys.platform != 'win32', reason='requires native Windows Job and IOCP')
@pytest.mark.asyncio
async def test_native_windows_grandchild_held_pipe_drains_after_leader_exit():
    from agents.core.workspace.win_job_process import OwnedJobProcess

    grandchild = 'import time; time.sleep(60)'
    script = ('import subprocess,sys; '
              f'subprocess.Popen([sys.executable,"-c",{grandchild!r}], '
              'stdin=subprocess.DEVNULL,stdout=sys.stdout,stderr=subprocess.DEVNULL); '
              'sys.stdout.write("grandchild-started\\n");sys.stdout.flush()')
    owner = OwnedJobProcess.spawn([sys.executable, '-c', script], cwd=os.getcwd(),
                                  env=dict(os.environ), memory_limit=512 * 1024 * 1024)
    try:
        await owner.start_io()
        writer = asyncio.create_task(owner.send(b''))
        assert await asyncio.wait_for(owner.read_line(bytearray()), 3) == b'grandchild-started'
        await writer
    finally:
        await owner.terminate_and_drain()
    assert owner.drained and owner.job is None


@pytest.mark.skipif(sys.platform != 'win32', reason='requires native Windows Job and OCR engine')
@pytest.mark.asyncio
async def test_native_windows_generated_pdf_ocr_all_pages(monkeypatch):
    from PIL import Image, ImageDraw, ImageFont

    from agents.core.workspace import extract, extract_process

    if extract._ocr_engine() is None:
        pytest.skip('no Windows OCR engine (Tesseract or built-in WinRT) available')
    font_path = 'C:\\Windows\\Fonts\\arial.ttf'
    if not os.path.isfile(font_path):
        pytest.skip('generated-input test font unavailable')
    image = Image.new('RGB', (1200, 300), 'white')
    ImageDraw.Draw(image).text((40, 70), 'SCANNEDWORD', fill='black',
                               font=ImageFont.truetype(font_path, 72))
    output = BytesIO()
    image.save(output, format='PDF', resolution=200)
    monkeypatch.setenv('NERVA_WORKSPACE_OCR', '1')
    monkeypatch.setenv('NERVA_WORKSPACE_KILLABLE_EXTRACTION', '1')
    result = await extract.extract_document(output.getvalue(), 'pdf', timeout=60)
    assert result.page_count == 1 and 'SCANNEDWORD' in result.segments[0].text.upper()
    assert 'ocr' in result.limits and 'job_commit' in result.limits
    assert extract_process._WINDOWS_OCR_NATIVE_ACCEPTED is True


def test_winrt_unicode_minus_returns_integer_discounts_and_romanian_cant_header():
    from agents.core.workspace.extract import _winrt_row_text

    # 1) 4-column table with Unicode minus ("\u2212") return quantity and damaged negative amount
    def return_page(scale, ret_amount='\u2212650'):
        rows = [
            ['Cod', 'Produs', 'Cant.', 'Valoare', 'Total'],
            ['A-1', 'Caiete', '4', '5,00', '20,00'],
            ['R-2', 'Retur', '\u22122', '3,25', ret_amount],
            ['B-3', 'Pixuri', '2', '1,50', '3,00'],
        ]
        lines = [{'text': value, 'x': x * 120 * scale, 'right': (x * 120 + 60) * scale,
                  'y': y * 42 * scale, 'h': 16 * scale}
                 for y, row in enumerate(rows) for x, value in enumerate(row)]
        return json.dumps({'text': ' '.join(c['text'] for c in lines),
                           'lines': lines, 'width': 640 * scale})

    recovered = _winrt_row_text(return_page(2), lambda s: return_page(s, '\u22126,50'))
    assert 'R-2 Retur \u22122 3,25 \u22126,50' in recovered

    # 2) 5-column discounted table with Romanian "Cant." / "Reducere" and integer discounts ("0", "4")
    def disc_page(scale, disc=''):
        rows = [
            ['Produs', 'Cant.', 'Preț', 'Reducere', 'Valoare'],
            ['Hârtie', '4', '12,50', '0', '50,00'],
            ['Dosare', '8', '4,25', disc, '30,00'],
            ['Retur', '\u22121', '7,00', '0', '\u22127,00'],
        ]
        lines = [{'text': value, 'x': x * 120 * scale, 'right': (x * 120 + 60) * scale,
                  'y': y * 42 * scale, 'h': 16 * scale}
                 for y, row in enumerate(rows) for x, value in enumerate(row) if value]
        return json.dumps({'text': ' '.join(c['text'] for c in lines),
                           'lines': lines, 'width': 640 * scale})

    fixed_disc = _winrt_row_text(disc_page(2), lambda s: disc_page(s, '4'))
    assert 'Dosare 8 4,25 4 30,00' in fixed_disc
    assert 'Retur \u22121 7,00 0 \u22127,00' in fixed_disc


def test_winrt_recovers_missing_leading_codes_when_two_anchor_rows_remain():
    from agents.core.workspace.extract import _winrt_row_text

    def order_page(scale, *, drop_codes=False, mismatch=False):
        rows = [
            ['SKU', 'Item', 'Qty', 'Price', 'Total'],
            ['SKU-01', 'Pens', '2', '2,25', '4,50'],
            ['' if drop_codes else 'SKU-02', 'Pads', '1', '3,00', '3,00'],
            ['SKU-03', 'Tape', '2', '4,00', '8,00'],
            ['' if drop_codes else ('BAD-99' if mismatch else 'SKU-04'), 'Clips', '3', '1,50', '4,50'],
        ]
        lines = [{'text': value, 'x': x * 120 * scale, 'right': (x * 120 + 60) * scale,
                  'y': y * 42 * scale, 'h': 16 * scale}
                 for y, row in enumerate(rows) for x, value in enumerate(row) if value]
        return json.dumps({'text': ' '.join(c['text'] for c in lines),
                           'lines': lines, 'width': 640 * scale})

    source = order_page(2, drop_codes=True)
    # Without retry, 2 missing codes still align because 2 anchor rows remain.
    aligned = _winrt_row_text(source)
    assert '| | Pads | 1 | 3,00 | 3,00 |' in aligned
    assert '| | Clips | 3 | 1,50 | 4,50 |' in aligned
    # With agreeing auxiliary scales, both dropped codes are recovered.
    recovered = _winrt_row_text(source, lambda s: order_page(s))
    assert 'SKU-02 Pads 1 3,00 3,00' in recovered
    assert 'SKU-04 Clips 3 1,50 4,50' in recovered
    # Disagreeing auxiliary code is refused rather than guessed.
    disagreed = iter([order_page(1.125), order_page(1.375, mismatch=True)])
    partial = _winrt_row_text(source, lambda _: next(disagreed))
    assert '| SKU-02 | Pads | 1 | 3,00 | 3,00 |' in partial
    assert '| | Clips | 3 | 1,50 | 4,50 |' in partial


def test_winrt_three_line_wrapped_descriptions_and_subtotal_tax_footer():
    from agents.core.workspace.extract import _winrt_row_text

    # 1) 3-line wrapped item descriptions across two rows
    cells = [
        ("Code", 10, 10), ("A1", 10, 80), ("B2", 10, 230),
        ("Description", 160, 10),
        ("Copy paper", 160, 80), ("for daily", 160, 110), ("office use", 160, 140),
        ("Black clips", 160, 230), ("assorted sizes", 160, 260), ("heavy duty", 160, 290),
        ("Qty", 430, 10), ("2", 430, 80), ("3", 430, 230),
        ("Amount", 570, 10), ("5.00", 570, 80), ("7.50", 570, 230),
        ("End", 10, 380),
    ]
    lines = [{"text": text, "x": x, "right": x + 8 * len(text), "y": y, "h": 18}
             for text, x, y in cells]
    wrapped_out = _winrt_row_text(json.dumps({"text": " ".join(c["text"] for c in lines), "lines": lines}))
    assert wrapped_out == (
        "Code Description Qty Amount\n"
        "A1 Copy paper for daily office use 2 5.00\n"
        "B2 Black clips assorted sizes heavy duty 3 7.50\n"
        "End"
    )

    # 2) Multi-row invoice footer (Subtotal + TVA + Total) still confirms broken Total decimal
    def footer_page(scale, broken=False):
        rows = [
            ['Code', 'Item', 'Qty', 'Price', 'Total'],
            ['K-4', 'Pens', '2', '2,25', '450' if broken else '4,50'],
            ['J-5', 'Pads', '1', '3,00', '3,00'],
            ['T-6', 'Tape', '2', '4,00', '8,00'],
            ['', '', '', 'Subtotal', '15,50'],
            ['', '', '', 'TVA', '0,00'],
            ['', '', '', 'Total', '1530' if broken else '15,50'],
        ]
        page_lines = [{'text': value, 'x': col * 120 * scale, 'right': (col * 120 + 60) * scale,
                       'y': idx * 42 * scale, 'h': 16 * scale}
                      for col in range(5) for idx, row in enumerate(rows) if (value := row[col])]
        return json.dumps({'text': ' '.join(c['text'] for c in page_lines),
                           'lines': page_lines, 'width': 640 * scale})

    footer_out = _winrt_row_text(footer_page(2, broken=True), lambda s: footer_page(s, broken=False))
    assert 'K-4 Pens 2 2,25 4,50' in footer_out
    assert '1530' not in footer_out
    assert footer_out.endswith('Subtotal\nTVA\nTotal\n15,50\n0,00\n15,50')


def test_winrt_repairs_confusable_skus_multiword_cells_and_romanian_diacritics():
    from agents.core.workspace.extract import _winrt_row_text

    def ro_page(scale, *, corrupt_primary=False):
        rows = [
            ['Cod', 'Produs', 'Cant', 'Preț', 'Valoare'],
            ['SKU-O1' if corrupt_primary else 'SKU-01', 'Hartie A4' if corrupt_primary else 'Hârtie A4', '2', '22,50', '45,00'],
            ['5KU-02' if corrupt_primary else 'SKU-02', '' if corrupt_primary else 'Dosare plic', '3', '4,00', '12,00'],
            ['SKU-03', 'Biblioraft', '1', '15,00', '15,00'],
        ]
        lines = [{'text': value, 'x': col * 140 * scale, 'right': (col * 140 + 80) * scale,
                  'y': idx * 42 * scale, 'h': 16 * scale}
                 for col in range(5) for idx, row in enumerate(rows) if (value := row[col])]
        return json.dumps({'text': ' '.join(c['text'] for c in lines), 'lines': lines, 'width': 740 * scale})

    repaired = _winrt_row_text(ro_page(2, corrupt_primary=True), lambda s: ro_page(s))
    assert 'SKU-01 Hârtie A4 2 22,50 45,00' in repaired
    assert 'SKU-02 Dosare plic 3 4,00 12,00' in repaired
    # Unrelated SKU disagreement is never overwritten.
    unrelated = ro_page(2, corrupt_primary=True).replace('SKU-O1', 'ABC-99')
    unrelated_out = _winrt_row_text(unrelated, lambda s: ro_page(s))
    assert 'ABC-99 Hartie A4 2 22,50 45,00' in unrelated_out


def test_winrt_repairs_decimal_separator_swaps_and_nonzero_vat_invoice_total():
    from agents.core.workspace.extract import _winrt_row_text

    def vat_page(scale, *, corrupt=False):
        rows = [
            ['Cod', 'Articol', 'Cant', 'Preț', 'Total'],
            ['K-4', 'Pixuri', '2', '2,25', '4.50' if corrupt else '4,50'],
            ['J-5', 'Caiete', '1', '3,00', '3100' if corrupt else '3,00'],
            ['T-6', 'Bandă', '2', '4,00', '8,00'],
            ['', '', '', 'Subtotal', '15,50'],
            ['', '', '', 'TVA', '2,95'],
            ['', '', '', 'Total', '18.45' if corrupt else '18,45'],
        ]
        lines = [{'text': value, 'x': col * 130 * scale, 'right': (col * 130 + 65) * scale,
                  'y': idx * 42 * scale, 'h': 16 * scale}
                 for col in range(5) for idx, row in enumerate(rows) if (value := row[col])]
        return json.dumps({'text': ' '.join(c['text'] for c in lines), 'lines': lines, 'width': 700 * scale})

    out = _winrt_row_text(vat_page(2, corrupt=True), lambda s: vat_page(s))
    assert 'K-4 Pixuri 2 2,25 4,50' in out
    assert 'J-5 Caiete 1 3,00 3,00' in out
    assert out.endswith('Subtotal\nTVA\nTotal\n15,50\n2,95\n18,45')


def test_winrt_bcp47_candidates_prioritize_romanian_for_bilingual_spec():
    from agents.core.workspace.extract import _WINRT_OCR_PS1, _winrt_bcp47_candidates

    assert _winrt_bcp47_candidates('') == 'ro-RO,en-US'
    assert _winrt_bcp47_candidates('eng+ron') == 'ro-RO,en-US'
    assert _winrt_bcp47_candidates('ron+eng') == 'ro-RO,en-US'
    assert _winrt_bcp47_candidates('eng') == 'en-US'
    assert _winrt_bcp47_candidates('fra+eng') == 'fr-FR,en-US'
    assert "$langTag -split ','" in _WINRT_OCR_PS1

