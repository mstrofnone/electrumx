from array import array
from unittest import mock

import pytest

from electrumx.lib.hash import HASHX_LEN
from electrumx.server.db import DB, NameProofSnapshot
from electrumx.server.history import ReverseHistoryResult


HASHX = b'\x33' * HASHX_LEN


def block_hash(height):
    return height.to_bytes(32, 'little')


def make_db(height=5, tx_counts=None):
    db = object.__new__(DB)
    db.db_height = height
    db.db_tip = block_hash(height)
    db.tx_counts = array('Q', tx_counts or [1, 3, 5, 8, 9, 11])
    db.history = mock.Mock()
    db.fs_block_hashes = mock.AsyncMock(
        side_effect=lambda at_height, count: [block_hash(at_height)] * count)
    db.fs_tx_hash = mock.Mock()
    return db


def history_result(items, *, exhausted=False, work_limited=False):
    return ReverseHistoryResult(
        items, exhausted, len(items), 1, work_limited)


def snapshot_for(db, height):
    return NameProofSnapshot(
        height, block_hash(height), db.tx_counts[height])


def test_snapshot_capture_is_fixed_at_height_hash_and_tx_count():
    db = make_db()

    snapshot = db.capture_name_proof_snapshot()
    db.db_height = 6
    db.db_tip = block_hash(6)
    db.tx_counts.append(12)

    assert snapshot == NameProofSnapshot(5, block_hash(5), 11)


@pytest.mark.parametrize('height,tx_counts', [
    (-1, []),
    (2, [1, 2]),
])
def test_snapshot_capture_rejects_incomplete_metadata(height, tx_counts):
    db = make_db()
    db.db_height = height
    db.tx_counts = array('Q', tx_counts)

    with pytest.raises(DB.SnapshotUnstable):
        db.capture_name_proof_snapshot()


@pytest.mark.asyncio
async def test_extension_excludes_later_transactions_but_preserves_snapshot():
    db = make_db(height=6, tx_counts=[1, 3, 5, 8, 9, 11, 12])
    snapshot = snapshot_for(db, 4)
    db.db_tip = block_hash(6)
    db.history.get_txnums_reverse.return_value = history_result(
        [(8, 7), (7, 6)], exhausted=True)
    db.fs_tx_hash.side_effect = lambda tx_num: (
        tx_num.to_bytes(32, 'little'), 4 if tx_num == 8 else 3)

    result = await db.name_proof_history(
        HASHX, snapshot, before_tx_num=snapshot.tx_count, row_hint=None,
        max_items=3, max_scanned=100, max_rows=10)

    assert [item.tx_num for item in result.items] == [8, 7]
    assert result.exhausted is True
    call = db.history.get_txnums_reverse.call_args
    assert call.kwargs['before_tx_num'] == 9
    assert db.fs_block_hashes.await_args_list == [
        mock.call(4, 1), mock.call(4, 1)]


@pytest.mark.asyncio
async def test_reorg_strictly_above_snapshot_does_not_invalidate():
    db = make_db()
    snapshot = snapshot_for(db, 3)
    db.db_tip = b'\x99' * 32
    db.history.get_txnums_reverse.return_value = history_result(
        [], exhausted=True)

    result = await db.name_proof_history(
        HASHX, snapshot, before_tx_num=0, row_hint=None,
        max_items=2, max_scanned=10, max_rows=10)

    assert result.items == []
    assert result.exhausted is True


@pytest.mark.asyncio
async def test_continuation_recovers_previous_page_height_at_snapshot():
    db = make_db()
    snapshot = snapshot_for(db, 3)
    db.history.get_txnums_reverse.return_value = history_result(
        [], exhausted=True)
    db.fs_tx_hash.return_value = (b'\x05' * 32, 2)

    result = await db.name_proof_history(
        HASHX, snapshot, before_tx_num=5, row_hint=2,
        max_items=2, max_scanned=10, max_rows=10)

    assert result.previous_height == 2
    db.fs_tx_hash.assert_called_once_with(5)


@pytest.mark.asyncio
async def test_reorg_at_snapshot_is_explicit():
    db = make_db()
    snapshot = snapshot_for(db, 3)
    db.fs_block_hashes.side_effect = None
    db.fs_block_hashes.return_value = [b'\x99' * 32]

    with pytest.raises(DB.SnapshotReorged):
        await db.name_proof_history(
            HASHX, snapshot, before_tx_num=0, row_hint=None,
            max_items=2, max_scanned=10, max_rows=10)
    db.history.get_txnums_reverse.assert_not_called()


@pytest.mark.asyncio
async def test_rollback_below_snapshot_is_unstable_not_reorged():
    db = make_db()
    snapshot = snapshot_for(db, 4)
    db.db_height = 3

    with pytest.raises(DB.SnapshotUnstable):
        await db.name_proof_history(
            HASHX, snapshot, before_tx_num=0, row_hint=None,
            max_items=2, max_scanned=10, max_rows=10)
    db.history.get_txnums_reverse.assert_not_called()


@pytest.mark.asyncio
async def test_reorg_after_history_read_discards_all_resolved_items():
    db = make_db()
    snapshot = snapshot_for(db, 3)
    db.fs_block_hashes.side_effect = [
        [block_hash(3)], [b'\x99' * 32]]
    db.history.get_txnums_reverse.return_value = history_result(
        [(5, 2)], exhausted=True)
    db.fs_tx_hash.return_value = (b'\x05' * 32, 2)

    with pytest.raises(DB.SnapshotReorged):
        await db.name_proof_history(
            HASHX, snapshot, before_tx_num=8, row_hint=2,
            max_items=2, max_scanned=10, max_rows=10)


@pytest.mark.asyncio
@pytest.mark.parametrize('tx_hash,height', [
    (None, 2),
    (b'', 2),
    (b'\x05' * 32, 4),
    (b'\x05' * 32, -1),
])
async def test_missing_or_above_snapshot_tx_metadata_is_unstable(tx_hash, height):
    db = make_db()
    snapshot = snapshot_for(db, 3)
    db.history.get_txnums_reverse.return_value = history_result(
        [(5, 2)], exhausted=True)
    db.fs_tx_hash.return_value = (tx_hash, height)

    with pytest.raises(DB.SnapshotUnstable):
        await db.name_proof_history(
            HASHX, snapshot, before_tx_num=8, row_hint=2,
            max_items=2, max_scanned=10, max_rows=10)


@pytest.mark.asyncio
async def test_work_cap_is_not_returned_as_history_end():
    db = make_db()
    snapshot = snapshot_for(db, 3)
    db.history.get_txnums_reverse.return_value = history_result(
        [(5, 2)], work_limited=True)

    with pytest.raises(DB.HistoryWorkLimit) as exc_info:
        await db.name_proof_history(
            HASHX, snapshot, before_tx_num=8, row_hint=2,
            max_items=2, max_scanned=1, max_rows=1)
    assert (exc_info.value.scanned, exc_info.value.rows) == (1, 1)
    db.fs_tx_hash.assert_not_called()


@pytest.mark.asyncio
async def test_snapshot_transaction_count_bound_is_checked_before_work():
    db = make_db()
    snapshot = snapshot_for(db, 3)

    with pytest.raises(ValueError):
        await db.name_proof_history(
            HASHX, snapshot, before_tx_num=snapshot.tx_count + 1,
            row_hint=None, max_items=2, max_scanned=10, max_rows=10)
    db.fs_block_hashes.assert_not_awaited()
    db.history.get_txnums_reverse.assert_not_called()


@pytest.mark.asyncio
async def test_missing_header_read_is_snapshot_unstable():
    db = make_db()
    snapshot = snapshot_for(db, 3)
    db.fs_block_hashes.side_effect = OSError('header file busy')

    with pytest.raises(DB.SnapshotUnstable):
        await db.name_proof_history(
            HASHX, snapshot, before_tx_num=0, row_hint=None,
            max_items=2, max_scanned=10, max_rows=10)
