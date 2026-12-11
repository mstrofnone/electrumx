import asyncio
import json
from unittest import mock

import pytest
from aiorpcx import RPCError

from electrumx.lib.coins import Namecoin
from electrumx.lib.hash import hash_to_hex_str, hex_str_to_hash
from electrumx.server.db import DB, NameHistoryItem, NameHistoryResult, NameProofSnapshot
from electrumx.server.name_proof import (
    NameProofCursor, encode_cursor, encoded_result_size, make_page,
)
from electrumx.server.session import ElectrumX, NameIndexElectrumX


SCRIPT_HASH = 'ab' * 32


def block_hash(height):
    return height.to_bytes(32, 'little')


def block_hash_hex(height):
    return hash_to_hex_str(block_hash(height))


def make_items(heights, *, first_tx_num=None):
    if not heights:
        return []
    first_tx_num = first_tx_num or len(heights)
    tx_nums = range(first_tx_num, first_tx_num - len(heights), -1)
    return [
        NameHistoryItem(
            hex_str_to_hash(f'{tx_num:064x}'), height, tx_num, tx_num % 65536)
        for height, tx_num in zip(heights, tx_nums)
    ]


def txid(item):
    return hash_to_hex_str(item.tx_hash)


class FakeDB:
    def __init__(self, items, *, snapshot_height=None, tx_count=None):
        self.items = sorted(items, key=lambda item: item.tx_num, reverse=True)
        self.by_tx_num = {item.tx_num: item for item in self.items}
        snapshot_height = snapshot_height or max(
            (item.height for item in self.items), default=199) + 1
        tx_count = tx_count or max(
            (item.tx_num for item in self.items), default=0) + 1
        self.snapshot = NameProofSnapshot(
            snapshot_height, block_hash(snapshot_height), tx_count)
        self.capture_name_proof_snapshot = mock.Mock(return_value=self.snapshot)
        self.name_proof_history = mock.AsyncMock(side_effect=self._history)
        self.validate_name_proof_snapshot = mock.AsyncMock()
        self.fs_block_hashes = mock.AsyncMock(
            side_effect=lambda height, count: [block_hash(height)] * count)
        self.history_error = None

    async def _history(self, hashX, snapshot, *, before_tx_num, row_hint,
                       max_items, max_scanned, max_rows):
        if self.history_error is not None:
            raise self.history_error
        eligible = [item for item in self.items if item.tx_num < before_tx_num]
        previous_height = None
        if row_hint is not None:
            previous = self.by_tx_num.get(before_tx_num)
            if previous is None:
                raise self.SnapshotUnstable('missing prior position')
            previous_height = previous.height
        selected = eligible[:max_items]
        return NameHistoryResult(
            selected, len(eligible) < max_items, len(selected), 1,
            previous_height)

    # Expose the real exception classes through this fake as the real DB does.
    from electrumx.server.db import DB
    SnapshotUnstable = DB.SnapshotUnstable


def make_session(items, *, snapshot_height=None, tx_count=None,
                 raw_overrides=None, merkle_overrides=None, positions=None):
    session = object.__new__(NameIndexElectrumX)
    session.coin = Namecoin
    session.env = mock.Mock(max_send=10_000_000)
    db = FakeDB(items, snapshot_height=snapshot_height, tx_count=tx_count)
    session.db = db
    session.bump_cost = mock.Mock()
    session.session_mgr = mock.Mock()
    session.session_mgr.limited_history = mock.AsyncMock()
    raw_overrides = raw_overrides or {}
    merkle_overrides = merkle_overrides or {}
    positions = positions or {}

    async def daemon_request(method, *args):
        assert method == 'getrawtransaction'
        value = raw_overrides.get(args[0], 'raw-' + args[0])
        if isinstance(value, BaseException):
            raise value
        return value

    async def transaction_merkle(txid_, height):
        value = merkle_overrides.get(txid_)
        if isinstance(value, BaseException):
            raise value
        return {
            'block_height': height,
            'merkle': [txid_],
            'pos': positions.get(txid_, 0),
        }

    async def block_header(height, cp_height):
        return {
            'header': 'header-' + str(height),
            'branch': ['branch-' + str(cp_height)],
            'root': 'root-' + str(cp_height),
        }

    session.daemon_request = mock.AsyncMock(side_effect=daemon_request)
    session.transaction_merkle = mock.AsyncMock(side_effect=transaction_merkle)
    session.block_header = mock.AsyncMock(side_effect=block_header)
    return session, db


async def get_page(session, *, cursor=None, cp_height=0, max_entries=20,
                   max_bytes=4_000_000):
    return await session.name_get_value_proof_page(SCRIPT_HASH, {
        'cursor': cursor,
        'cp_height': cp_height,
        'max_entries': max_entries,
        'max_bytes': max_bytes,
    })


def test_features_preserve_generic_fields_and_derive_page_cap():
    env = mock.Mock(
        report_services=[], coin=Namecoin, max_send=10_000_000)

    generic = ElectrumX.server_features(env)
    features = NameIndexElectrumX.server_features(env)

    for key, value in generic.items():
        assert features[key] == value
    capability = features['namecoin_name_value_proof_page']
    assert capability['hard_max_bytes'] == 10_000_000 - 1024
    assert capability['default_max_bytes'] == 4_000_000
    assert NameIndexElectrumX.PROTOCOL_MAX == (1, 6, 0)


def test_page_handler_requires_existing_143_protocol_not_a_new_version_gate():
    session = object.__new__(NameIndexElectrumX)
    session.set_request_handlers((1, 4, 2))
    assert 'blockchain.name.get_value_proof_page' not in session.request_handlers

    session.set_request_handlers((1, 4, 3))
    assert session.request_handlers[
        'blockchain.name.get_value_proof_page'] == session.name_get_value_proof_page
    assert session.request_handlers[
        'blockchain.name.get_value_proof'] == session.name_get_value_proof


@pytest.mark.asyncio
async def test_more_than_100_updates_paginate_deterministically():
    items = make_items(list(range(1001, 1106)))
    session, db = make_session(items)

    pages = []
    cursor = None
    while True:
        page = await get_page(session, cursor=cursor)
        pages.append(page)
        assert page['cursor'] == cursor
        assert page['snapshot'] == pages[0]['snapshot']
        if page['complete']:
            assert page['terminal'] == 'history_end'
            assert page['next_cursor'] is None
            break
        assert page['terminal'] is None
        assert page['next_cursor']
        assert page['updates']
        cursor = page['next_cursor']

    assert [len(page['updates']) for page in pages] == [20, 20, 20, 20, 20, 5]
    aggregate = [update for page in pages for update in page['updates']]
    assert len(aggregate) == 105
    txids = [update['tx'].removeprefix('raw-') for update in aggregate]
    assert txids == [txid(item) for item in items]
    assert all(
        call.kwargs['max_items'] == 21
        for call in db.name_proof_history.await_args_list)
    session.session_mgr.limited_history.assert_not_awaited()

    middle_options = {
        'cursor': pages[1]['next_cursor'],
        'cp_height': 0,
        'max_entries': 20,
        'max_bytes': 4_000_000,
    }
    retry = await session.name_get_value_proof_page(SCRIPT_HASH, middle_options)
    assert retry == pages[2]


@pytest.mark.asyncio
async def test_same_block_updates_follow_transaction_order_across_pages():
    items = make_items([500, 500, 500], first_tx_num=30)
    positions = {txid(item): index for index, item in zip((2, 1, 0), items)}
    session, _db = make_session(items, positions=positions)

    first = await get_page(session, max_entries=1)
    second = await get_page(
        session, cursor=first['next_cursor'], max_entries=1)
    third = await get_page(
        session, cursor=second['next_cursor'], max_entries=1)

    assert [page['updates'][0]['tx_merkle']['pos']
            for page in (first, second, third)] == [2, 1, 0]
    assert [page['updates'][0]['height']
            for page in (first, second, third)] == [500, 500, 500]
    assert third['complete'] is True


@pytest.mark.asyncio
async def test_checkpoint_entry_and_header_cross_page_boundary():
    items = make_items([110, 105, 100, 90], first_tx_num=40)
    session, _db = make_session(items, snapshot_height=120)

    first = await get_page(session, cp_height=100, max_entries=2)
    final = await get_page(
        session, cursor=first['next_cursor'], cp_height=100, max_entries=2)

    assert first['complete'] is False
    assert [update['height'] for update in first['updates']] == [110, 105]
    assert final['complete'] is True
    assert final['terminal'] == 'checkpoint'
    assert [update['height'] for update in final['updates']] == [100]
    assert final['updates'][0]['header'] == {
        'header': 'header-100', 'branch': ['branch-100'], 'root': 'root-100'}
    assert session.daemon_request.await_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize('gap,expected_heights,terminal', [
    (35_999, [136_000, 100_001], 'history_end'),
    (36_000, [136_000], 'expired_gap'),
    (36_001, [136_000], 'expired_gap'),
])
async def test_expiration_boundaries_match_legacy(gap, expected_heights, terminal):
    items = make_items([136_000, 136_000 - gap], first_tx_num=20)
    session, _db = make_session(items, snapshot_height=136_100)

    page = await get_page(session)

    assert [update['height'] for update in page['updates']] == expected_heights
    assert page['terminal'] == terminal
    assert page['complete'] is True


@pytest.mark.asyncio
@pytest.mark.parametrize('gap', [36_000, 36_001])
async def test_full_page_can_be_followed_by_empty_expiration_terminal(gap):
    items = make_items([136_000, 136_000 - gap], first_tx_num=20)
    session, _db = make_session(items, snapshot_height=136_100)

    first = await get_page(session, max_entries=1)
    final = await get_page(
        session, cursor=first['next_cursor'], max_entries=1)

    assert first['complete'] is False
    assert len(first['updates']) == 1
    assert final == {
        'version': 1,
        'scripthash': SCRIPT_HASH,
        'cp_height': 0,
        'cursor': first['next_cursor'],
        'snapshot': first['snapshot'],
        'updates': [],
        'complete': True,
        'terminal': 'expired_gap',
        'next_cursor': None,
    }
    # The server adds no trusted-terminal exception.  The client must still
    # verify that the newest returned transaction is FIRSTUPDATE/checkpoint
    # anchored; an unanchored NAME_UPDATE remains a verification failure.
    assert session.daemon_request.await_count == 1


@pytest.mark.asyncio
async def test_nonexpired_cross_page_link_uses_newer_update_height():
    items = make_items([136_000, 100_001], first_tx_num=20)
    session, _db = make_session(items, snapshot_height=136_100)

    first = await get_page(session, max_entries=1)
    final = await get_page(
        session, cursor=first['next_cursor'], max_entries=1)

    assert final['complete'] is True
    assert final['terminal'] == 'history_end'
    assert [update['height'] for update in final['updates']] == [100_001]


@pytest.mark.asyncio
async def test_cursor_allows_changing_entry_and_byte_budgets():
    items = make_items([100, 99, 98], first_tx_num=20)
    session, _db = make_session(items, snapshot_height=120)

    first = await get_page(session, max_entries=1, max_bytes=5000)
    second = await get_page(
        session, cursor=first['next_cursor'], max_entries=2, max_bytes=6000)

    assert len(first['updates']) == 1
    assert len(second['updates']) == 2
    assert second['complete'] is True
    assert second['snapshot'] == first['snapshot']
    assert second['cp_height'] == first['cp_height']


@pytest.mark.asyncio
async def test_raw_transactions_are_scoped_to_snapshot_indexed_blocks():
    items = make_items([100], first_tx_num=10)
    session, db = make_session(items, snapshot_height=120)

    page = await get_page(session)

    assert page['updates'][0]['tx'] == 'raw-' + txid(items[0])
    session.daemon_request.assert_awaited_once_with(
        'getrawtransaction', txid(items[0]), False, block_hash_hex(100))
    db.fs_block_hashes.assert_awaited_once_with(100, 1)


@pytest.mark.asyncio
async def test_first_empty_history_is_server_purported_absence_only():
    session, _db = make_session([], snapshot_height=200, tx_count=1)

    page = await get_page(session)

    assert page['updates'] == []
    assert page['complete'] is True
    assert page['terminal'] == 'history_end'
    assert page['next_cursor'] is None
    session.daemon_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_continuation_history_end_is_rejected_as_invalid_cursor():
    items = make_items([100], first_tx_num=10)
    session, db = make_session(items, snapshot_height=120)
    cursor = encode_cursor(NameProofCursor(
        genesis_hash=Namecoin.GENESIS_HASH,
        scripthash=SCRIPT_HASH,
        cp_height=0,
        snapshot_height=120,
        snapshot_hash=block_hash_hex(120),
        snapshot_tx_count=11,
        before_tx_num=10,
        row_hint=10,
    ))

    with pytest.raises(RPCError) as exc_info:
        await get_page(session, cursor=cursor)
    assert exc_info.value.code == -32040
    assert db.name_proof_history.await_count == 1
    session.daemon_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_full_history_ending_page_is_final_without_empty_continuation():
    items = make_items([100, 99], first_tx_num=20)
    session, _db = make_session(items, snapshot_height=120)

    page = await get_page(session, max_entries=2)

    assert len(page['updates']) == 2
    assert page['complete'] is True
    assert page['terminal'] == 'history_end'
    assert page['next_cursor'] is None


@pytest.mark.asyncio
@pytest.mark.parametrize('options', [
    {'unknown': 1},
    {'max_entries': True},
    {'max_entries': 0},
    {'max_entries': 101},
    {'max_bytes': 1.0},
    {'max_bytes': 0},
    {'cp_height': -1},
])
async def test_malformed_options_are_rejected_before_any_db_work(options):
    session, db = make_session(make_items([100]))

    with pytest.raises(RPCError) as exc_info:
        await session.name_get_value_proof_page(SCRIPT_HASH, options)
    assert exc_info.value.code == 1
    db.capture_name_proof_snapshot.assert_not_called()
    db.name_proof_history.assert_not_awaited()
    session.daemon_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_invalid_scripthash_cursor_and_checkpoint_precede_history_work():
    session, db = make_session(make_items([100], first_tx_num=10), snapshot_height=120)

    with pytest.raises(RPCError) as exc_info:
        await session.name_get_value_proof_page('not-a-hash', {})
    assert exc_info.value.code == 1
    with pytest.raises(RPCError) as exc_info:
        await get_page(session, cursor='not-a-cursor')
    assert exc_info.value.code == -32040
    with pytest.raises(RPCError) as exc_info:
        await get_page(session, cp_height=121)
    assert exc_info.value.code == 1

    db.name_proof_history.assert_not_awaited()
    session.daemon_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_complete_result_byte_boundary_is_exact():
    items = make_items([100], first_tx_num=10)
    baseline_session, _db = make_session(items, snapshot_height=120)
    baseline = await get_page(baseline_session)
    size = len(json.dumps(baseline).encode())

    exact_session, _db = make_session(items, snapshot_height=120)
    exact = await get_page(exact_session, max_bytes=size)
    assert exact == baseline

    small_session, _db = make_session(items, snapshot_height=120)
    with pytest.raises(RPCError) as exc_info:
        await get_page(small_session, max_bytes=size - 1)
    assert exc_info.value.code == -32043
    assert small_session.transaction_merkle.await_count == 1


@pytest.mark.asyncio
async def test_tiny_budget_rejects_first_entry_before_backend_expansion():
    items = make_items([100], first_tx_num=10)
    session, _db = make_session(items, snapshot_height=120)

    with pytest.raises(RPCError) as exc_info:
        await get_page(session, max_bytes=1)

    assert exc_info.value.code == -32043
    session.daemon_request.assert_not_awaited()
    session.transaction_merkle.assert_not_awaited()


@pytest.mark.asyncio
async def test_oversized_later_raw_entry_returns_prior_page_without_advancing():
    items = make_items([100, 99], first_tx_num=20)
    first_session, _db = make_session(items, snapshot_height=120)
    first_page = await get_page(first_session, max_entries=1)

    minimal_second = {
        'height': 99,
        'tx': '',
        'tx_merkle': {'merkle': [], 'pos': 0},
    }
    minimal_final = make_page(
        SCRIPT_HASH, 0, None, (120, block_hash_hex(120)),
        first_page['updates'] + [minimal_second],
        complete=True, terminal='history_end', next_cursor=None)
    budget = max(encoded_result_size(minimal_final),
                 encoded_result_size(first_page))
    assert encoded_result_size(first_page) <= budget

    session, _db = make_session(
        items, snapshot_height=120,
        raw_overrides={txid(items[1]): '00' * 100_000})
    page = await get_page(session, max_entries=2, max_bytes=budget)

    assert page == first_page
    assert page['complete'] is False
    assert page['next_cursor'] == first_page['next_cursor']
    assert session.daemon_request.await_count == 2
    assert session.transaction_merkle.await_count == 1

    retry = await get_page(session, max_entries=2, max_bytes=budget)
    assert retry == first_page


@pytest.mark.asyncio
async def test_oversized_first_raw_entry_is_entry_too_large_not_a_skipped_page():
    items = make_items([100], first_tx_num=10)
    baseline_session, _db = make_session(items, snapshot_height=120)
    baseline = await get_page(baseline_session)
    without_raw = dict(baseline['updates'][0], tx='')
    budget = encoded_result_size(dict(baseline, updates=[without_raw]))

    session, _db = make_session(
        items, snapshot_height=120,
        raw_overrides={txid(items[0]): '00' * 100_000})
    with pytest.raises(RPCError) as exc_info:
        await get_page(session, max_bytes=budget)

    assert exc_info.value.code == -32043
    assert session.daemon_request.await_count == 1
    session.transaction_merkle.assert_not_awaited()


@pytest.mark.asyncio
async def test_checkpoint_header_is_not_expanded_after_tx_proof_overflow():
    items = make_items([100], first_tx_num=10)
    baseline_session, _db = make_session(items, snapshot_height=120)
    baseline = await get_page(baseline_session, cp_height=100)
    without_header = dict(baseline['updates'][0])
    del without_header['header']
    no_header_size = encoded_result_size(dict(baseline, updates=[without_header]))

    session, _db = make_session(items, snapshot_height=120)
    with pytest.raises(RPCError) as exc_info:
        await get_page(session, cp_height=100, max_bytes=no_header_size - 1)
    assert exc_info.value.code == -32043
    session.block_header.assert_not_awaited()

    header_session, _db = make_session(items, snapshot_height=120)
    with pytest.raises(RPCError) as exc_info:
        await get_page(header_session, cp_height=100, max_bytes=no_header_size)
    assert exc_info.value.code == -32043
    header_session.block_header.assert_awaited_once_with(100, 100)


@pytest.mark.asyncio
async def test_daemon_failure_after_prior_entries_never_returns_partial_final():
    items = make_items([100, 99], first_tx_num=20)
    session, _db = make_session(
        items, snapshot_height=120,
        raw_overrides={txid(items[1]): RPCError(2, 'daemon failed')})

    with pytest.raises(RPCError) as exc_info:
        await get_page(session)

    assert exc_info.value.code == 2
    assert session.daemon_request.await_count == 2
    assert session.transaction_merkle.await_count == 1
    session.bump_cost.assert_any_call(1.0)


@pytest.mark.asyncio
async def test_merkle_inconsistency_is_snapshot_unstable_and_precharged():
    items = make_items([100], first_tx_num=10)
    session, _db = make_session(
        items, snapshot_height=120,
        merkle_overrides={txid(items[0]): RPCError(1, 'tx missing from block')})

    with pytest.raises(RPCError) as exc_info:
        await get_page(session)

    assert exc_info.value.code == -32042
    session.bump_cost.assert_any_call(0.25)


@pytest.mark.asyncio
@pytest.mark.parametrize('error,code', [
    (DB.HistoryWorkLimit(10, 2), -32044),
    (DB.SnapshotReorged('reorged'), -32041),
    (DB.SnapshotUnstable('unstable'), -32042),
])
async def test_history_errors_keep_distinct_application_codes(error, code):
    session, db = make_session(make_items([100]))
    db.history_error = error

    with pytest.raises(RPCError) as exc_info:
        await get_page(session)

    assert exc_info.value.code == code
    assert session.bump_cost.call_args_list[0] == mock.call(
        session.NAME_PROOF_PAGE_HISTORY_COST)
    session.daemon_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_snapshot_reorg_before_expansion_discards_page():
    session, db = make_session(make_items([100]))
    db.validate_name_proof_snapshot.side_effect = DB.SnapshotReorged('reorged')

    with pytest.raises(RPCError) as exc_info:
        await get_page(session)

    assert exc_info.value.code == -32041
    session.daemon_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_raw_block_hash_failure_is_charged_and_snapshot_unstable():
    session, db = make_session(make_items([100]))
    db.fs_block_hashes.side_effect = DB.DBError('header unavailable')

    with pytest.raises(RPCError) as exc_info:
        await get_page(session)

    assert exc_info.value.code == -32042
    session.bump_cost.assert_any_call(1.0)
    session.daemon_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancellation_propagates_without_error_or_absence_conversion():
    items = make_items([100], first_tx_num=10)
    session, _db = make_session(
        items,
        raw_overrides={txid(items[0]): asyncio.CancelledError()})

    with pytest.raises(asyncio.CancelledError):
        await get_page(session)
