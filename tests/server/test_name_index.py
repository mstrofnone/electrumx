import json
from unittest import mock

import pytest
from aiorpcx import RPCError

from electrumx.lib.coins import Namecoin
from electrumx.lib.hash import hex_str_to_hash
from electrumx.server.session import NameIndexElectrumX


SCRIPT_HASH = 'ab' * 32
TXID_OLD = '11' * 32
TXID_MIDDLE = '22' * 32
TXID_NEW = '33' * 32


def block_hash_hex(height):
    return height.to_bytes(32, 'big').hex()


def history_entry(txid, height):
    return hex_str_to_hash(txid), height


def merkle_result(txid, height):
    return {'block_height': height, 'merkle': [txid], 'pos': height % 7}


def make_session(history, max_send=Namecoin.DEFAULT_MAX_SEND):
    session = object.__new__(NameIndexElectrumX)
    session.coin = Namecoin
    session.env = mock.Mock(max_send=max_send)
    session.db = mock.Mock()
    session.session_mgr = mock.Mock()
    session.session_mgr.limited_history = mock.AsyncMock(
        return_value=(history, 0.25))
    session.bump_cost = mock.Mock()

    async def fs_block_hashes(height, count):
        assert count == 1
        return [height.to_bytes(32, 'little')]

    async def daemon_request(method, *args):
        assert method == 'getrawtransaction'
        return 'raw-' + args[0]

    async def transaction_merkle(txid, height):
        return merkle_result(txid, height)

    async def block_header(height, cp_height):
        return {
            'header': 'header-' + str(height),
            'branch': ['branch-' + str(cp_height)],
            'root': 'root-' + str(cp_height),
        }

    session.db.fs_block_hashes = mock.AsyncMock(side_effect=fs_block_hashes)
    session.daemon_request = mock.AsyncMock(side_effect=daemon_request)
    session.transaction_merkle = mock.AsyncMock(
        side_effect=transaction_merkle)
    session.block_header = mock.AsyncMock(side_effect=block_header)
    return session


@pytest.mark.asyncio
async def test_name_proof_uses_block_hash_and_preserves_response_shape():
    height = 100_000
    session = make_session([history_entry(TXID_OLD, height)])

    result = await session.name_get_value_proof(SCRIPT_HASH)

    assert result == {
        SCRIPT_HASH: [{
            'height': height,
            'tx': 'raw-' + TXID_OLD,
            'tx_merkle': {'merkle': [TXID_OLD], 'pos': height % 7},
        }],
    }
    session.db.fs_block_hashes.assert_awaited_once_with(height, 1)
    session.daemon_request.assert_awaited_once_with(
        'getrawtransaction', TXID_OLD, False, block_hash_hex(height))
    session.transaction_merkle.assert_awaited_once_with(TXID_OLD, height)
    session.block_header.assert_not_awaited()


@pytest.mark.asyncio
async def test_name_proof_empty_history():
    session = make_session([])

    assert await session.name_get_value_proof(SCRIPT_HASH) == {SCRIPT_HASH: []}
    session.db.fs_block_hashes.assert_not_awaited()
    session.daemon_request.assert_not_awaited()
    session.transaction_merkle.assert_not_awaited()
    session.block_header.assert_not_awaited()


@pytest.mark.asyncio
async def test_name_proof_is_confirmed_newest_first_and_stops_at_checkpoint():
    session = make_session([
        history_entry(TXID_OLD, 90),
        history_entry(TXID_MIDDLE, 100),
        history_entry(TXID_NEW, 110),
    ])

    result = await session.name_get_value_proof(SCRIPT_HASH, 100)

    assert result == {
        SCRIPT_HASH: [
            {
                'height': 110,
                'tx': 'raw-' + TXID_NEW,
                'tx_merkle': {'merkle': [TXID_NEW], 'pos': 5},
            },
            {
                'height': 100,
                'tx': 'raw-' + TXID_MIDDLE,
                'tx_merkle': {'merkle': [TXID_MIDDLE], 'pos': 2},
                'header': {
                    'header': 'header-100',
                    'branch': ['branch-100'],
                    'root': 'root-100',
                },
            },
        ],
    }
    session.session_mgr.limited_history.assert_awaited_once_with(
        hex_str_to_hash(SCRIPT_HASH)[:11])
    assert session.daemon_request.await_args_list == [
        mock.call('getrawtransaction', TXID_NEW, False, block_hash_hex(110)),
        mock.call('getrawtransaction', TXID_MIDDLE, False,
                  block_hash_hex(100)),
    ]
    session.block_header.assert_awaited_once_with(100, 100)
    assert mock.call(90, 1) not in session.db.fs_block_hashes.await_args_list


@pytest.mark.asyncio
@pytest.mark.parametrize('gap,expected_heights', (
    (35_999, [136_000, 100_001]),
    (36_000, [136_000]),
    (36_001, [136_000]),
))
async def test_name_proof_expiration_boundaries(gap, expected_heights):
    newer_height = 136_000
    older_height = newer_height - gap
    session = make_session([
        history_entry(TXID_OLD, older_height),
        history_entry(TXID_NEW, newer_height),
    ])

    result = await session.name_get_value_proof(SCRIPT_HASH)

    assert [update['height'] for update in result[SCRIPT_HASH]] == (
        expected_heights)


@pytest.mark.asyncio
@pytest.mark.parametrize('cp_height', (-1, 'invalid', None, [], {}))
async def test_name_proof_rejects_malformed_checkpoint_before_lookup(cp_height):
    session = make_session([history_entry(TXID_OLD, 100)])

    with pytest.raises(RPCError):
        await session.name_get_value_proof(SCRIPT_HASH, cp_height)

    session.session_mgr.limited_history.assert_not_awaited()
    session.daemon_request.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('scripthash', (None, 'invalid', '00' * 31))
async def test_name_proof_rejects_malformed_scripthash_before_lookup(scripthash):
    session = make_session([history_entry(TXID_OLD, 100)])

    with pytest.raises(RPCError):
        await session.name_get_value_proof(scripthash, 100)

    session.session_mgr.limited_history.assert_not_awaited()
    session.daemon_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_name_proof_propagates_block_hash_lookup_failure():
    session = make_session([history_entry(TXID_OLD, 100)])
    error = LookupError('header database unavailable')
    session.db.fs_block_hashes.side_effect = error

    with pytest.raises(LookupError) as exc_info:
        await session.name_get_value_proof(SCRIPT_HASH)

    assert exc_info.value is error
    session.daemon_request.assert_not_awaited()
    session.transaction_merkle.assert_not_awaited()


@pytest.mark.asyncio
async def test_name_proof_propagates_transaction_lookup_failure():
    session = make_session([history_entry(TXID_OLD, 100)])
    error = RPCError(2, 'transaction lookup failed')
    session.daemon_request.side_effect = error

    with pytest.raises(RPCError) as exc_info:
        await session.name_get_value_proof(SCRIPT_HASH)

    assert exc_info.value is error
    session.transaction_merkle.assert_not_awaited()
    session.block_header.assert_not_awaited()


@pytest.mark.asyncio
async def test_name_proof_response_size_boundary():
    history = [history_entry(TXID_OLD, 100_000)]
    session = make_session(history)
    result = await session.name_get_value_proof(SCRIPT_HASH)
    encoded_size = len(json.dumps(result).encode())

    exact_session = make_session(history, max_send=encoded_size)
    assert await exact_session.name_get_value_proof(SCRIPT_HASH) == result

    small_session = make_session(history, max_send=encoded_size - 1)
    with pytest.raises(RPCError, match='name proof response too large'):
        await small_session.name_get_value_proof(SCRIPT_HASH)
    assert small_session.daemon_request.await_count == 1
    assert small_session.transaction_merkle.await_count == 1


@pytest.mark.asyncio
async def test_name_proof_minimal_entry_overflow_precedes_backend_work():
    session = make_session([history_entry(TXID_OLD, 100_000)], max_send=1)

    with pytest.raises(RPCError, match='name proof response too large'):
        await session.name_get_value_proof(SCRIPT_HASH)

    session.db.fs_block_hashes.assert_not_awaited()
    session.daemon_request.assert_not_awaited()
    session.transaction_merkle.assert_not_awaited()
    session.block_header.assert_not_awaited()


@pytest.mark.asyncio
async def test_name_proof_entry_cap_precedes_backend_work():
    entry_count = NameIndexElectrumX.NAME_PROOF_MAX_ENTRIES + 1
    history = [history_entry(f'{n:064x}', 100_000 + n)
               for n in range(entry_count)]
    session = make_session(history)

    with pytest.raises(RPCError, match='update limit'):
        await session.name_get_value_proof(SCRIPT_HASH)

    session.db.fs_block_hashes.assert_not_awaited()
    session.daemon_request.assert_not_awaited()
    session.transaction_merkle.assert_not_awaited()
    session.block_header.assert_not_awaited()


@pytest.mark.asyncio
async def test_name_proof_expiration_precedes_entry_cap():
    older = [history_entry(f'{n:064x}', 90_000 + n)
             for n in range(NameIndexElectrumX.NAME_PROOF_MAX_ENTRIES)]
    history = older + [history_entry(TXID_NEW, 136_000)]
    session = make_session(history)

    result = await session.name_get_value_proof(SCRIPT_HASH)

    assert [update['height'] for update in result[SCRIPT_HASH]] == [136_000]
    assert session.daemon_request.await_count == 1
    assert session.transaction_merkle.await_count == 1


@pytest.mark.asyncio
async def test_name_proof_oversized_response_stops_backend_expansion():
    entry_count = 12
    history = [history_entry(f'{n:064x}', 100_000 + n)
               for n in range(entry_count)]
    session = make_session(history)

    # Size-model regression from c2ce5de: these are not claimed to be valid
    # Namecoin transactions.  Formerly all twelve were expanded and the method
    # returned 12,001,690 bytes despite Namecoin's 10,000,000-byte MAX_SEND.
    async def oversized_transaction(method, *args):
        assert method == 'getrawtransaction'
        return '00' * 500_000

    session.daemon_request.side_effect = oversized_transaction
    with pytest.raises(RPCError, match='name proof response too large'):
        await session.name_get_value_proof(SCRIPT_HASH)

    # The tenth raw transaction crosses the budget.  Its Merkle proof and all
    # remaining backend work are skipped rather than returning a partial chain.
    assert session.daemon_request.await_count == 10
    assert session.db.fs_block_hashes.await_count == 10
    assert session.transaction_merkle.await_count == 9
    session.block_header.assert_not_awaited()
