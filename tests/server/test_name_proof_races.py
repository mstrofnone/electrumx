import asyncio
from unittest import mock

import pytest
from aiorpcx import RPCError

from electrumx.lib.coins import Namecoin
from electrumx.server.db import DB, NameHistoryItem, NameProofSnapshot
from electrumx.lib.hash import hex_str_to_hash
from electrumx.lib.util import pack_le_uint64
from tests.server.test_name_proof_session import (
    block_hash, get_page, make_items, make_session, txid,
)


@pytest.mark.asyncio
async def test_same_name_new_block_is_excluded_from_existing_snapshot():
    items = make_items([100, 90], first_tx_num=30)
    session, db = make_session(items, snapshot_height=120)
    first = await get_page(session, max_entries=1)

    new_item = NameHistoryItem(
        hex_str_to_hash(f'{40:064x}'), 121, 40, 40)
    db.items = [new_item] + db.items
    db.by_tx_num[40] = new_item

    final = await get_page(
        session, cursor=first['next_cursor'], max_entries=1)

    assert final['snapshot'] == first['snapshot']
    assert final['complete'] is True
    assert final['terminal'] == 'history_end'
    assert [update['tx'] for update in final['updates']] == [
        'raw-' + txid(items[1])]
    assert 'raw-' + txid(new_item) not in [
        update['tx'] for update in first['updates'] + final['updates']]
    assert db.name_proof_history.await_args_list[-1].kwargs[
        'before_tx_num'] == items[0].tx_num


@pytest.mark.asyncio
async def test_reorg_at_snapshot_after_prior_page_discards_continuation():
    items = make_items([100, 99], first_tx_num=20)
    session, db = make_session(items, snapshot_height=120)
    first = await get_page(session, max_entries=1)
    db.validate_name_proof_snapshot.side_effect = DB.SnapshotReorged(
        'snapshot reorged')

    with pytest.raises(RPCError) as exc_info:
        await get_page(session, cursor=first['next_cursor'], max_entries=1)

    assert exc_info.value.code == -32041
    # Only the prior page was expanded; the invalid continuation returns no
    # partial response and performs no new daemon work.
    assert session.daemon_request.await_count == 1


@pytest.mark.asyncio
async def test_reorg_during_backend_expansion_discards_whole_response():
    items = make_items([100, 99], first_tx_num=20)
    session, db = make_session(items, snapshot_height=120)
    db.validate_name_proof_snapshot.side_effect = [
        None, DB.SnapshotReorged('reorg during expansion')]

    with pytest.raises(RPCError) as exc_info:
        await get_page(session)

    assert exc_info.value.code == -32041
    assert session.daemon_request.await_count == 2


@pytest.mark.asyncio
async def test_snapshot_extension_does_not_invalidate_continuation():
    items = make_items([100, 99], first_tx_num=20)
    session, db = make_session(items, snapshot_height=120)
    first = await get_page(session, max_entries=1)

    async def extension_check(snapshot):
        # A strict reorg above H is simulated by a new tip; H itself remains
        # canonical, so validation succeeds without changing the page.
        assert snapshot == db.snapshot
    db.validate_name_proof_snapshot.side_effect = extension_check

    final = await get_page(session, cursor=first['next_cursor'], max_entries=1)
    assert final['snapshot'] == first['snapshot']
    assert final['complete'] is True


@pytest.mark.asyncio
async def test_cancellation_of_inflight_daemon_call_leaves_no_partial_result():
    items = make_items([100], first_tx_num=10)
    session, _db = make_session(items, snapshot_height=120)
    started = asyncio.Event()
    blocker = asyncio.Event()

    async def hanging_daemon(method, *args):
        started.set()
        await blocker.wait()
        raise AssertionError('unreachable')

    session.daemon_request.side_effect = hanging_daemon
    task = asyncio.create_task(get_page(session))
    await asyncio.wait_for(started.wait(), timeout=1)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert task.done()
    assert task.cancelled()
    session.transaction_merkle.assert_not_awaited()


@pytest.mark.asyncio
async def test_external_timeout_cancels_work_without_partial_final_page():
    items = make_items([100], first_tx_num=10)
    session, _db = make_session(items, snapshot_height=120)
    started = asyncio.Event()
    blocker = asyncio.Event()

    async def hanging_daemon(method, *args):
        started.set()
        await blocker.wait()
        raise AssertionError('unreachable')

    session.daemon_request.side_effect = hanging_daemon

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(get_page(session), timeout=0.02)

    assert started.is_set()
    session.transaction_merkle.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancellation_during_history_read_is_not_work_limit_or_absence():
    items = make_items([100], first_tx_num=10)
    session, db = make_session(items, snapshot_height=120)
    started = asyncio.Event()
    blocker = asyncio.Event()

    async def hanging_history(*args, **kwargs):
        started.set()
        await blocker.wait()
        raise AssertionError('unreachable')

    db.name_proof_history.side_effect = hanging_history
    task = asyncio.create_task(get_page(session))
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    session.daemon_request.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('missing_hashes', [[], [None], [b'\0' * 31]])
async def test_missing_indexed_hash_during_expansion_is_snapshot_unstable(
        missing_hashes):
    items = make_items([100, 99], first_tx_num=20)
    session, db = make_session(items, snapshot_height=120)

    async def indexed_hashes(height, count):
        assert count == 1
        if height == 99:
            return missing_hashes
        return [block_hash(height)]

    db.fs_block_hashes.side_effect = indexed_hashes

    with pytest.raises(RPCError) as exc_info:
        await get_page(session)

    assert exc_info.value.code == -32042
    assert exc_info.value.message == 'snapshot_unstable'
    # The first entry was expanded, but no partial page is returned when the
    # second entry's indexed header is missing.
    assert session.daemon_request.await_count == 1
    assert session.transaction_merkle.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('header_error', [
    DB.DBError('header database failed'),
    IndexError('header index failed'),
    OSError('header read failed'),
])
async def test_entry_indexed_header_failure_is_unstable_without_partial_page(
        header_error):
    items = make_items([100, 99], first_tx_num=20)
    session, db = make_session(items, snapshot_height=120)

    async def indexed_hashes(height, count):
        assert count == 1
        if height == 99:
            raise header_error
        return [block_hash(height)]

    db.fs_block_hashes.side_effect = indexed_hashes

    with pytest.raises(RPCError) as exc_info:
        await get_page(session)

    assert exc_info.value.code == -32042
    assert exc_info.value.message == 'snapshot_unstable'
    # The first entry was expanded, but the second indexed-header failure
    # prevents its daemon lookup and no partial page escapes.
    assert session.daemon_request.await_count == 1
    assert session.transaction_merkle.await_count == 1


def use_real_header_hashing(db, raw_headers, header_lengths):
    db.coin = Namecoin
    db.DBError = DB.DBError
    db.header_len = mock.Mock(side_effect=header_lengths.__getitem__)
    db.read_headers_array = mock.AsyncMock(
        side_effect=lambda height, count: [raw_headers[height]])

    async def fs_block_hashes(height, count):
        return await DB.fs_block_hashes(db, height, count)

    db.fs_block_hashes = mock.AsyncMock(side_effect=fs_block_hashes)


@pytest.mark.asyncio
@pytest.mark.parametrize('header_len,actual_length', (
    (80, 0), (80, 79),
    (240, 0), (240, 239),
    (320, 0), (320, 319),
))
async def test_short_snapshot_header_is_unstable_never_reorged(
        header_len, actual_length):
    session, db = make_session(
        make_items([100], first_tx_num=10), snapshot_height=120)
    snapshot_height = db.snapshot.height
    db.db_height = snapshot_height
    use_real_header_hashing(
        db, {snapshot_height: b'S' * actual_length},
        {snapshot_height: header_len})
    db.SnapshotReorged = DB.SnapshotReorged

    async def validate_snapshot(snapshot):
        return await DB.validate_name_proof_snapshot(db, snapshot)

    db.validate_name_proof_snapshot = mock.AsyncMock(
        side_effect=validate_snapshot)

    with pytest.raises(RPCError) as exc_info:
        await get_page(session)

    assert exc_info.value.code == -32042
    assert exc_info.value.message == 'snapshot_unstable'
    session.daemon_request.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('header_len,actual_length', (
    (80, 0), (80, 79),
    (240, 0), (240, 239),
    (320, 0), (320, 319),
))
async def test_short_entry_header_is_unstable_without_partial_response(
        header_len, actual_length):
    session, db = make_session(
        make_items([100, 99], first_tx_num=20), snapshot_height=120)
    use_real_header_hashing(
        db,
        {100: b'H' * 80, 99: b'E' * actual_length},
        {100: 80, 99: header_len})

    with pytest.raises(RPCError) as exc_info:
        await get_page(session)

    assert exc_info.value.code == -32042
    assert exc_info.value.message == 'snapshot_unstable'
    # The valid first entry was expanded, but the truncated second header
    # prevents a bogus daemon lookup and no partial page escapes.
    assert session.daemon_request.await_count == 1
    assert session.transaction_merkle.await_count == 1


def use_real_dynamic_header_offsets(db, short_height):
    snapshot = db.snapshot
    db.coin = Namecoin
    db.DBError = DB.DBError
    db.SnapshotReorged = DB.SnapshotReorged
    db.db_height = snapshot.height

    def read_offset(position, size):
        assert size == 8
        height = position // 8
        if height == short_height:
            return b'\0' * 7
        return pack_le_uint64(height * 80)

    db.headers_offsets_file = mock.Mock()
    db.headers_offsets_file.read.side_effect = read_offset
    db.headers_file = mock.Mock()
    db.headers_file.read.side_effect = (
        lambda offset, size: bytes([offset // 80]) * size)
    db.dynamic_header_offset = (
        lambda height: DB.dynamic_header_offset(db, height))
    db.dynamic_header_len = (
        lambda height: DB.dynamic_header_len(db, height))
    db.header_offset = db.dynamic_header_offset
    db.header_len = db.dynamic_header_len

    async def read_headers(start_height, count):
        return await DB.read_headers(db, start_height, count)

    async def read_headers_array(start_height, count):
        return await DB.read_headers_array(db, start_height, count)

    async def fs_block_hashes(height, count):
        return await DB.fs_block_hashes(db, height, count)

    async def validate_snapshot(current_snapshot):
        return await DB.validate_name_proof_snapshot(db, current_snapshot)

    db.read_headers = read_headers
    db.read_headers_array = read_headers_array
    db.fs_block_hashes = mock.AsyncMock(side_effect=fs_block_hashes)
    db.validate_name_proof_snapshot = mock.AsyncMock(
        side_effect=validate_snapshot)
    raw_snapshot_header = bytes([snapshot.height]) * 80
    db.snapshot = NameProofSnapshot(
        snapshot.height, Namecoin.header_hash(raw_snapshot_header),
        snapshot.tx_count)
    db.capture_name_proof_snapshot.return_value = db.snapshot


@pytest.mark.asyncio
async def test_short_snapshot_dynamic_offset_is_snapshot_unstable():
    session, db = make_session(
        make_items([100], first_tx_num=10), snapshot_height=120)
    use_real_dynamic_header_offsets(db, db.snapshot.height)

    with pytest.raises(RPCError) as exc_info:
        await get_page(session)

    assert exc_info.value.code == -32042
    assert exc_info.value.message == 'snapshot_unstable'
    session.daemon_request.assert_not_awaited()
    session.transaction_merkle.assert_not_awaited()


@pytest.mark.asyncio
async def test_short_second_entry_dynamic_offset_has_no_partial_page():
    items = make_items([100, 99], first_tx_num=20)
    session, db = make_session(items, snapshot_height=120)
    use_real_dynamic_header_offsets(db, items[1].height)

    with pytest.raises(RPCError) as exc_info:
        await get_page(session)

    assert exc_info.value.code == -32042
    assert exc_info.value.message == 'snapshot_unstable'
    # The first entry was expanded, but the second short offset prevents its
    # daemon lookup and no partial page escapes.
    assert session.daemon_request.await_count == 1
    assert session.transaction_merkle.await_count == 1
