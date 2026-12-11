import random

import pytest

import electrumx.server.history as history_module
from electrumx.lib.hash import HASHX_LEN
from electrumx.lib.util import pack_be_uint16, pack_le_uint64
from electrumx.server.history import History
from electrumx.server.storage import LevelDB


HASHX = b'\x42' * HASHX_LEN


def packed(tx_nums):
    return b''.join(pack_le_uint64(tx_num)[:5] for tx_num in tx_nums)


def put_rows(history, rows, hashX=HASHX):
    for flush_id, tx_nums in rows:
        history.db.put(hashX + pack_be_uint16(flush_id), packed(tx_nums))


def reverse(history, before, **kwargs):
    return history.get_txnums_reverse(
        HASHX, before_tx_num=before, max_items=1000,
        max_scanned=1000, max_rows=1000, **kwargs)


@pytest.fixture
def history(tmp_path):
    LevelDB.import_module()
    result = History()
    result.db = LevelDB(str(tmp_path / 'history'), False)
    yield result
    result.db.close()


def test_empty_history_is_exhausted_without_work(history):
    result = reverse(history, 100)

    assert result.items == []
    assert result.exhausted is True
    assert result.work_limited is False
    assert (result.scanned, result.rows) == (0, 0)


def test_forward_reverse_equivalence_and_row_boundaries(history):
    rows = [(0, [0, 1, 2]), (1, [3, 4]), (4, [5, 6, 8, 9])]
    put_rows(history, rows)
    forward = list(history.get_txnums(HASHX, limit=None))

    for before in range(12):
        result = reverse(history, before)
        expected = [tx_num for tx_num in forward if tx_num < before][::-1]
        assert [tx_num for tx_num, _ in result.items] == expected
        assert result.exhausted is True
        assert result.work_limited is False
        assert result.scanned == len(expected)

    result = reverse(history, 6)
    assert result.items == [(5, 4), (4, 1), (3, 1), (2, 0), (1, 0), (0, 0)]


def big_endian_array(typecode, initializer=()):
    """Emulate array('Q', bytes) byte interpretation, not a BE runtime."""
    assert typecode == 'Q'
    if isinstance(initializer, (bytes, bytearray)):
        raw = initializer
        initializer = (
            int.from_bytes(raw[offset:offset + 8], 'big')
            for offset in range(0, len(raw), 8))
    return list(initializer)


def test_row_txnums_explicit_little_endian_vector(monkeypatch):
    raw = bytes.fromhex(
        '0000000000'  # 0
        '0100000000'  # 1
        '0201000000'  # 258
        '0504030201'  # 0x0102030405
        'ffffffffff'  # 2**40 - 1
    )
    expected = [0, 1, 258, 0x0102030405, 2**40 - 1]
    padded = b''.join(
        raw[offset:offset + 5] + b'\0' * 3
        for offset in range(0, len(raw), 5))
    assert big_endian_array('Q', padded) != expected

    monkeypatch.setattr(history_module, 'array', big_endian_array)

    assert list(History._row_txnums(raw)) == expected


def test_forward_reverse_equivalence_with_big_endian_array_emulation(
        history, monkeypatch):
    monkeypatch.setattr(history_module, 'array', big_endian_array)
    rows = [
        (0, [0, 1, 258]),
        (1, [2**32, 0x0102030405, 0x0102030406]),
        (4, [2**40 - 2, 2**40 - 1]),
    ]
    put_rows(history, rows)
    forward = list(history.get_txnums(HASHX, limit=None))

    for before in (0, 1, 2, 259, 2**32, 0x0102030406, 2**40):
        result = reverse(history, before)
        expected = [tx_num for tx_num in forward if tx_num < before][::-1]
        assert [tx_num for tx_num, _ in result.items] == expected
        assert result.exhausted is True
        assert result.work_limited is False
        assert result.scanned == len(expected)

    first = history.get_txnums_reverse(
        HASHX, before_tx_num=2**40, max_items=3,
        max_scanned=1000, max_rows=1000)
    continuation = history.get_txnums_reverse(
        HASHX, before_tx_num=first.items[-1][0],
        row_hint=first.items[-1][1], max_items=1000,
        max_scanned=1000, max_rows=1000)
    assert [tx_num for tx_num, _ in first.items + continuation.items] == \
        forward[::-1]


def test_item_bound_is_not_exhaustion_and_pages_make_progress(history):
    put_rows(history, [(0, range(6))])

    first = history.get_txnums_reverse(
        HASHX, before_tx_num=6, max_items=2, max_scanned=10, max_rows=10)
    assert first.items == [(5, 0), (4, 0)]
    assert first.exhausted is False
    assert first.work_limited is False

    second = history.get_txnums_reverse(
        HASHX, before_tx_num=4, row_hint=0, max_items=2,
        max_scanned=10, max_rows=10)
    assert second.items == [(3, 0), (2, 0)]

    third = history.get_txnums_reverse(
        HASHX, before_tx_num=2, row_hint=0, max_items=2,
        max_scanned=10, max_rows=10)
    assert third.items == [(1, 0), (0, 0)]
    assert third.exhausted is False


class CountingIterator:
    def __init__(self, iterator, owner):
        self.iterator = iterator
        self.owner = owner

    def __iter__(self):
        return self

    def __next__(self):
        key, value = next(self.iterator)
        self.owner['reads'].append(key)
        return key, value

    def seek(self, key):
        self.owner['seeks'].append(key)
        return self.iterator.seek(key)


def instrument(history):
    counters = {'reads': [], 'seeks': []}
    original = history.db.iterator

    def iterator(*args, **kwargs):
        return CountingIterator(original(*args, **kwargs), counters)

    history.db.iterator = iterator
    return counters


def test_valid_hint_avoids_normal_full_rescan(history):
    put_rows(history, [(0, [0, 1, 2]), (1, [3, 4]), (2, [5, 6])])
    counters = instrument(history)

    result = history.get_txnums_reverse(
        HASHX, before_tx_num=4, row_hint=1, max_items=2,
        max_scanned=10, max_rows=10)

    assert result.items == [(3, 1), (2, 0)]
    assert counters['reads'] == [
        HASHX + pack_be_uint16(1), HASHX + pack_be_uint16(0)]
    assert counters['seeks'] == [HASHX + pack_be_uint16(1) + b'\0']


@pytest.mark.parametrize('row_hint', [0, 1, 9, 65535])
def test_missing_stale_and_repartitioned_hints_fall_back(history, row_hint):
    put_rows(history, [(0, [0, 1]), (2, [2, 3]), (7, [4, 5])])

    result = reverse(history, 4, row_hint=row_hint)

    assert result.items == [(3, 2), (2, 2), (1, 0), (0, 0)]
    assert result.exhausted is True
    assert result.work_limited is False


def test_scan_and_row_caps_are_work_limits_not_terminal(history):
    put_rows(history, [(0, [0, 1, 2]), (1, [3, 4, 5])])

    scan_limited = history.get_txnums_reverse(
        HASHX, before_tx_num=6, max_items=10, max_scanned=2, max_rows=10)
    assert scan_limited.items == [(5, 1), (4, 1)]
    assert scan_limited.scanned == 2
    assert scan_limited.exhausted is False
    assert scan_limited.work_limited is True

    row_limited = history.get_txnums_reverse(
        HASHX, before_tx_num=6, max_items=10, max_scanned=10, max_rows=1)
    assert row_limited.items == [(5, 1), (4, 1), (3, 1)]
    assert row_limited.rows == 1
    assert row_limited.exhausted is False
    assert row_limited.work_limited is True


def test_exact_work_cap_can_still_prove_exhaustion(history):
    put_rows(history, [(0, [0, 1])])

    result = history.get_txnums_reverse(
        HASHX, before_tx_num=2, max_items=10, max_scanned=2, max_rows=1)

    assert result.items == [(1, 0), (0, 0)]
    assert result.exhausted is True
    assert result.work_limited is False


def test_rollback_invalidates_hint_without_skipping_history(history):
    put_rows(history, [(0, [0, 1]), (1, [2, 3]), (2, [4, 5])])
    history.flush_count = 2

    history.backup([HASHX], 4)
    result = reverse(history, 5, row_hint=2)

    assert [tx_num for tx_num, _ in result.items] == [3, 2, 1, 0]
    assert result.exhausted is True


def test_randomized_histories_match_forward_reference(history):
    rng = random.Random(981723)
    expected = []
    rows = []
    next_tx_num = 0
    for flush_id in range(1, 15):
        row = list(range(next_tx_num, next_tx_num + rng.randrange(1, 9)))
        next_tx_num = row[-1] + 1
        rows.append((flush_id, row))
        expected.extend(row)
    put_rows(history, rows)

    for _ in range(100):
        before = rng.randrange(next_tx_num + 3)
        max_items = rng.randrange(1, 10)
        result = history.get_txnums_reverse(
            HASHX, before_tx_num=before, max_items=max_items,
            max_scanned=1000, max_rows=1000)
        reference = [n for n in expected if n < before][::-1]
        assert [n for n, _ in result.items] == reference[:max_items]
        assert result.exhausted is (len(reference) < max_items)


def test_invalid_internal_limits_are_rejected(history):
    with pytest.raises(ValueError):
        history.get_txnums_reverse(
            HASHX, before_tx_num=1, max_items=0,
            max_scanned=1, max_rows=1)
    with pytest.raises(ValueError):
        history.get_txnums_reverse(
            HASHX, before_tx_num=1, max_items=1,
            max_scanned=-1, max_rows=1)
