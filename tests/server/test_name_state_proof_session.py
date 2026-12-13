import asyncio
import copy
import json
from pathlib import Path
from unittest import mock

import pytest
from aiorpcx import Request, RPCError, handler_invocation

from electrumx.lib.coins import Namecoin
from electrumx.lib.hash import hex_str_to_hash
from electrumx.server.daemon import DaemonError
from electrumx.server.db import DB
from electrumx.server.name_state_proof import (
    STATE_PROOF_BACKEND_ERROR, STATE_PROOF_INVALID_RESPONSE,
    STATE_PROOF_PREACTIVATION, STATE_PROOF_REORG,
    STATE_PROOF_RESOURCE_LIMIT, STATE_PROOF_UNAVAILABLE,
    STATE_PROOF_UNSUPPORTED,
)
from electrumx.server.session import ElectrumX, NameIndexElectrumX


NAME_HEX = '642f78'
STATE_HASH = '11' * 32
COMMITMENT_HASH = '22' * 32
BRANCH_HASH = '33' * 32
CORE_VECTORS = json.loads((
    Path(__file__).parent / 'data' / 'core_name_state_proof_v1.json'
).read_text(encoding='ascii'))['vectors']


def valid_response():
    return {
        'version': 1,
        'name_hex': NAME_HEX,
        'state': {'height': 100, 'block_hash': STATE_HASH},
        'commitment': {
            'height': 101,
            'block_hash': COMMITMENT_HASH,
            'coinbase': '0100000001',
            'tx_merkle': {'merkle': [BRANCH_HASH], 'pos': 0},
        },
        'proof': {'format': 'nmc-radix-v1', 'bytes': '01020000'},
    }


def valid_header(parent_hash=STATE_HASH):
    return b'\0' * 4 + hex_str_to_hash(parent_hash) + b'\0' * 44


class FakeDB:
    def __init__(self, response):
        self.expected = [
            hex_str_to_hash(response['state']['block_hash']),
            hex_str_to_hash(response['commitment']['block_hash']),
        ]
        self.state_height = response['state']['height']
        self.commitment_height = response['commitment']['height']
        self.hash_results = []
        self.header_results = []
        self.fs_block_hashes = mock.AsyncMock(side_effect=self._block_hashes)
        self.raw_header = mock.AsyncMock(side_effect=self._raw_header)

    async def _block_hashes(self, height, count):
        assert (height, count) == (self.state_height, 2)
        result = self.hash_results.pop(0) if self.hash_results else self.expected
        if isinstance(result, BaseException):
            raise result
        return copy.deepcopy(result)

    async def _raw_header(self, height):
        assert height == self.commitment_height
        result = self.header_results.pop(0) if self.header_results else valid_header()
        if isinstance(result, BaseException):
            raise result
        return result


def make_session(response=None):
    response = copy.deepcopy(response or valid_response())
    session = object.__new__(NameIndexElectrumX)
    session.coin = Namecoin
    session.env = mock.Mock(max_send=10_000_000)
    session.db = FakeDB(response)
    session.bump_cost = mock.Mock()
    session.session_mgr = mock.Mock()
    session.session_mgr.daemon = mock.Mock(spec=['getnamestateproof'])
    session.session_mgr.daemon.getnamestateproof = mock.AsyncMock(
        return_value=copy.deepcopy(response))
    session.session_mgr.limited_history = mock.AsyncMock()
    session.daemon_request = mock.AsyncMock()
    session.transaction_merkle = mock.AsyncMock()
    session.name_get_value_proof = mock.AsyncMock()
    session.name_get_value_proof_page = mock.AsyncMock()
    return session


def assert_no_history_fallback(session):
    session.session_mgr.limited_history.assert_not_awaited()
    session.daemon_request.assert_not_awaited()
    session.transaction_merkle.assert_not_awaited()
    session.name_get_value_proof.assert_not_awaited()
    session.name_get_value_proof_page.assert_not_awaited()


async def assert_async_error(code, awaitable):
    with pytest.raises(RPCError) as exc_info:
        await awaitable
    assert exc_info.value.code == code


def test_features_and_handlers_are_independent_of_protocol_max():
    env = mock.Mock(report_services=[], coin=Namecoin, max_send=10_000_000)
    generic = ElectrumX.server_features(env)
    features = NameIndexElectrumX.server_features(env)

    for key, value in generic.items():
        assert features[key] == value
    assert features['namecoin_name_state_proof'] == {
        'version': 1, 'proof_format': 'nmc-radix-v1',
        'max_proof_bytes': 1_048_576,
    }
    assert NameIndexElectrumX.PROTOCOL_MAX == (1, 6, 0)

    session = object.__new__(NameIndexElectrumX)
    session.set_request_handlers((1, 4, 2))
    assert 'blockchain.name.get_state_proof' not in session.request_handlers
    session.set_request_handlers((1, 4, 3))
    assert session.request_handlers[
        'blockchain.name.get_state_proof'] == session.name_get_state_proof


@pytest.mark.asyncio
@pytest.mark.parametrize('commitment_hash', [None, COMMITMENT_HASH])
@pytest.mark.parametrize('proof_bytes', ['01000000', '01020000'])
async def test_valid_latest_and_pinned_proofs_round_trip(
        commitment_hash, proof_bytes):
    response = valid_response()
    response['proof']['bytes'] = proof_bytes
    session = make_session(response)

    result = await session.name_get_state_proof(NAME_HEX, commitment_hash)

    assert result == response
    assert 'root' not in result
    session.session_mgr.daemon.getnamestateproof.assert_awaited_once_with(
        NAME_HEX, commitment_hash)
    assert session.db.fs_block_hashes.await_count == 2
    assert session.db.raw_header.await_count == 2
    assert_no_history_fallback(session)


@pytest.mark.asyncio
@pytest.mark.parametrize('vector', CORE_VECTORS, ids=lambda vector: vector['label'])
async def test_generated_core_v1_vectors_round_trip(vector):
    response = copy.deepcopy(vector['response'])
    request = vector['request']
    session = make_session(response)
    state_header = bytes.fromhex(vector['headers']['state'])
    commitment_header = bytes.fromhex(vector['headers']['commitment'])
    canonical_hashes = [
        Namecoin.header_hash(state_header),
        Namecoin.header_hash(commitment_header),
    ]
    assert canonical_hashes == session.db.expected
    session.db.hash_results = [canonical_hashes, canonical_hashes]
    session.db.header_results = [commitment_header, commitment_header]

    result = await session.name_get_state_proof(
        request['name_hex'], request['commitment_block_hash'])

    assert result == response
    assert 'root' not in result
    session.session_mgr.daemon.getnamestateproof.assert_awaited_once_with(
        request['name_hex'], request['commitment_block_hash'])
    assert_no_history_fallback(session)


@pytest.mark.asyncio
@pytest.mark.parametrize('name_hex,block_hash', [
    (None, None), ('', None), ('0', None), ('GG', None), ('AA', None),
    ('00' * 256, None), (NAME_HEX, '00'), (NAME_HEX, False),
])
async def test_invalid_arguments_fail_before_daemon(name_hex, block_hash):
    session = make_session()

    await assert_async_error(
        1, session.name_get_state_proof(name_hex, block_hash))
    session.session_mgr.daemon.getnamestateproof.assert_not_awaited()
    session.db.fs_block_hashes.assert_not_awaited()
    assert_no_history_fallback(session)


@pytest.mark.asyncio
async def test_options_and_extra_arguments_are_rejected_by_dispatch():
    session = make_session()
    handler = session.name_get_state_proof

    with pytest.raises(RPCError):
        handler_invocation(handler, Request(
            'blockchain.name.get_state_proof',
            [NAME_HEX, None, {'max_proof_bytes': 10}]))
    with pytest.raises(RPCError):
        handler_invocation(handler, Request(
            'blockchain.name.get_state_proof',
            {'name_hex': NAME_HEX, 'options': {}}))
    session.session_mgr.daemon.getnamestateproof.assert_not_awaited()


@pytest.mark.asyncio
async def test_unknown_response_fields_fail_before_chain_work():
    response = valid_response()
    response['root'] = '00' * 32
    session = make_session(response)

    await assert_async_error(
        STATE_PROOF_INVALID_RESPONSE, session.name_get_state_proof(NAME_HEX))
    session.db.fs_block_hashes.assert_not_awaited()
    assert_no_history_fallback(session)


@pytest.mark.asyncio
@pytest.mark.parametrize('wrong_index', [0, 1])
async def test_noncanonical_state_or_commitment_hash_is_reorg(wrong_index):
    session = make_session()
    wrong = copy.deepcopy(session.db.expected)
    wrong[wrong_index] = bytes(32)

    session.db.hash_results = [wrong]

    await assert_async_error(
        STATE_PROOF_REORG, session.name_get_state_proof(NAME_HEX, COMMITMENT_HASH))
    assert session.db.fs_block_hashes.await_count == 1
    assert_no_history_fallback(session)


@pytest.mark.asyncio
async def test_commitment_header_must_have_the_stated_parent():
    session = make_session()
    session.db.header_results = [valid_header('44' * 32)]

    await assert_async_error(
        STATE_PROOF_REORG, session.name_get_state_proof(NAME_HEX))
    assert_no_history_fallback(session)


@pytest.mark.asyncio
@pytest.mark.parametrize('commitment_hash', [None, COMMITMENT_HASH])
async def test_post_response_reorg_race_fails_even_for_null_latest(commitment_hash):
    session = make_session()
    forked = copy.deepcopy(session.db.expected)
    forked[1] = bytes(32)
    session.db.hash_results = [session.db.expected, forked]

    await assert_async_error(
        STATE_PROOF_REORG, session.name_get_state_proof(NAME_HEX, commitment_hash))
    assert session.db.fs_block_hashes.await_count == 2
    assert session.db.raw_header.await_count == 1
    assert_no_history_fallback(session)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', [
    DB.DBError('missing header'), IndexError('rollback'), OSError('I/O'),
])
async def test_unavailable_indexed_headers_are_not_absence(failure):
    session = make_session()
    session.db.hash_results = [failure]

    await assert_async_error(
        STATE_PROOF_UNAVAILABLE, session.name_get_state_proof(NAME_HEX))
    assert_no_history_fallback(session)


@pytest.mark.asyncio
@pytest.mark.parametrize('payload,expected', [
    ({'code': -32601, 'message': 'Method not found'}, STATE_PROOF_UNSUPPORTED),
    ({'code': -8, 'message': 'NMC1 preactivation'}, STATE_PROOF_PREACTIVATION),
    ({'code': -1, 'message': 'proof data pruned/unavailable'},
     STATE_PROOF_UNAVAILABLE),
    ({'code': -1, 'message': 'proof too large'}, STATE_PROOF_RESOURCE_LIMIT),
    ({'code': -1, 'message': 'database failed'}, STATE_PROOF_BACKEND_ERROR),
])
async def test_daemon_errors_are_mapped_without_history_fallback(payload, expected):
    session = make_session()
    session.session_mgr.daemon.getnamestateproof.side_effect = DaemonError(payload)

    await assert_async_error(
        expected, session.name_get_state_proof(NAME_HEX, COMMITMENT_HASH))
    session.db.fs_block_hashes.assert_not_awaited()
    assert_no_history_fallback(session)


@pytest.mark.asyncio
async def test_oversized_response_is_resource_error_without_chain_or_history_work():
    response = valid_response()
    response['proof']['bytes'] = '01' + '00' * 1_048_576
    session = make_session(response)

    await assert_async_error(
        STATE_PROOF_RESOURCE_LIMIT, session.name_get_state_proof(NAME_HEX))
    session.db.fs_block_hashes.assert_not_awaited()
    assert_no_history_fallback(session)


@pytest.mark.asyncio
async def test_cancellation_propagates_and_leaves_no_fallback_work():
    session = make_session()
    started = asyncio.Event()

    async def pending_daemon(*_args):
        started.set()
        await asyncio.Event().wait()

    session.session_mgr.daemon.getnamestateproof.side_effect = pending_daemon
    task = asyncio.create_task(session.name_get_state_proof(NAME_HEX))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    session.db.fs_block_hashes.assert_not_awaited()
    assert_no_history_fallback(session)


@pytest.mark.asyncio
async def test_timeout_stays_distinct_from_absence_and_backend_errors():
    session = make_session()
    session.session_mgr.daemon.getnamestateproof.side_effect = asyncio.TimeoutError

    with pytest.raises(asyncio.TimeoutError):
        await session.name_get_state_proof(NAME_HEX)
    session.db.fs_block_hashes.assert_not_awaited()
    assert_no_history_fallback(session)


@pytest.mark.asyncio
async def test_cancellation_during_final_chain_recheck_returns_nothing():
    session = make_session()
    started = asyncio.Event()
    calls = 0

    async def pending_final_header(_height):
        nonlocal calls
        calls += 1
        if calls == 2:
            started.set()
            await asyncio.Event().wait()
        return valid_header()

    session.db.raw_header.side_effect = pending_final_header
    task = asyncio.create_task(session.name_get_state_proof(NAME_HEX))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert session.db.fs_block_hashes.await_count == 2
    assert session.db.raw_header.await_count == 2
    assert_no_history_fallback(session)
