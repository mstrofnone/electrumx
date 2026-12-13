import asyncio
import copy
from unittest import mock

import pytest
from aiorpcx import RPCError

from electrumx.server.daemon import Daemon, DaemonError
from electrumx.server.name_proof import (
    JSONRPC_ENVELOPE_RESERVE, encoded_result_size,
)
from electrumx.server.name_state_proof import (
    MAX_COINBASE_BYTES, MAX_MERKLE_BRANCH_HASHES, MAX_PROOF_BYTES,
    STATE_PROOF_BACKEND_ERROR, STATE_PROOF_INVALID_RESPONSE,
    STATE_PROOF_PREACTIVATION, STATE_PROOF_REORG,
    STATE_PROOF_RESOURCE_LIMIT, STATE_PROOF_UNAVAILABLE,
    STATE_PROOF_UNSUPPORTED, map_state_proof_daemon_error,
    state_proof_feature, validate_state_proof_request,
    validate_state_proof_response,
)


NAME_HEX = '642f78'
STATE_HASH = '11' * 32
COMMITMENT_HASH = '22' * 32
BRANCH_HASH = '33' * 32
MAX_SEND = 10_000_000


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


def validate(response, *, name_hex=NAME_HEX, commitment_hash=COMMITMENT_HASH,
             max_send=MAX_SEND):
    return validate_state_proof_response(
        response, name_hex=name_hex, commitment_block_hash=commitment_hash,
        max_send=max_send)


def assert_error(code, function, *args, **kwargs):
    with pytest.raises(RPCError) as exc_info:
        function(*args, **kwargs)
    assert exc_info.value.code == code


def set_path(response, path, value):
    target = response
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value


def test_feature_is_independent_and_fixed():
    assert state_proof_feature() == {
        'version': 1,
        'proof_format': 'nmc-radix-v1',
        'max_proof_bytes': 1_048_576,
    }


@pytest.mark.parametrize('proof_bytes', ['01000000', '01020000'])
def test_valid_absence_and_inclusion_envelopes_are_preserved(proof_bytes):
    response = valid_response()
    response['proof']['bytes'] = proof_bytes

    result = validate(response, commitment_hash=None)

    assert result == response
    assert result is not response
    assert result['commitment']['coinbase'] == response['commitment']['coinbase']
    assert result['commitment']['tx_merkle'] == response['commitment']['tx_merkle']
    assert 'root' not in result


def test_maximum_raw_name_is_bounded():
    maximal = '00' * 255
    assert validate_state_proof_request(maximal, COMMITMENT_HASH) == (
        maximal, COMMITMENT_HASH)
    assert_error(1, validate_state_proof_request, '00' * 256, None)


@pytest.mark.parametrize('name_hex', [
    None, 0, False, b'00', '', '0', 'gg', 'AA', '00 11', '0x00',
])
def test_invalid_name_hex_is_rejected(name_hex):
    assert_error(1, validate_state_proof_request, name_hex, None)


@pytest.mark.parametrize('block_hash', [
    0, False, b'11', '', '00', '11' * 31, '11' * 33,
    'GG' * 32, 'AA' * 32, [],
])
def test_invalid_commitment_hash_is_rejected(block_hash):
    assert_error(1, validate_state_proof_request, NAME_HEX, block_hash)


@pytest.mark.parametrize('path', [
    (), ('state',), ('commitment',), ('commitment', 'tx_merkle'), ('proof',),
])
@pytest.mark.parametrize('missing', [False, True])
def test_exact_response_fields_are_enforced(path, missing):
    response = valid_response()
    target = response
    for key in path:
        target = target[key]
    if missing:
        target.pop(next(iter(target)))
    else:
        target['unknown'] = None

    assert_error(STATE_PROOF_INVALID_RESPONSE, validate, response)


@pytest.mark.parametrize('path,value', [
    (('version',), True),
    (('version',), 1.0),
    (('version',), 2),
    (('name_hex',), b'642f78'),
    (('name_hex',), '642F78'),
    (('name_hex',), '00'),
    (('state',), []),
    (('state', 'height'), True),
    (('state', 'height'), 100.0),
    (('state', 'block_hash'), 'AB' * 32),
    (('commitment', 'height'), '101'),
    (('commitment', 'block_hash'), 22),
    (('commitment', 'coinbase'), b'01'),
    (('commitment', 'coinbase'), 'AA'),
    (('commitment', 'tx_merkle'), []),
    (('commitment', 'tx_merkle', 'merkle'), (BRANCH_HASH,)),
    (('commitment', 'tx_merkle', 'merkle'), ['CD' * 32]),
    (('commitment', 'tx_merkle', 'pos'), False),
    (('commitment', 'tx_merkle', 'pos'), 1),
    (('proof', 'format'), 'nmc-radix-v2'),
    (('proof', 'format'), 1),
    (('proof', 'bytes'), b'01000000'),
    (('proof', 'bytes'), '0100000'),
    (('proof', 'bytes'), '02000000'),
    (('proof', 'bytes'), '01'),
])
def test_response_types_versions_and_hashes_are_strict(path, value):
    response = valid_response()
    set_path(response, path, value)

    assert_error(STATE_PROOF_INVALID_RESPONSE, validate, response)


@pytest.mark.parametrize('state_height,commitment_height', [
    (-1, 0), (0, 0), (100, 100), (100, 102), (2**32 - 1, 2**32),
])
def test_h_plus_one_relationship_is_required(state_height, commitment_height):
    response = valid_response()
    response['state']['height'] = state_height
    response['commitment']['height'] = commitment_height

    assert_error(STATE_PROOF_INVALID_RESPONSE, validate, response)


def test_explicit_commitment_cannot_be_substituted():
    assert_error(
        STATE_PROOF_INVALID_RESPONSE, validate, valid_response(),
        commitment_hash='44' * 32)


def test_oversized_proof_is_a_resource_error_not_absence():
    response = valid_response()
    response['proof']['bytes'] = '01' + '00' * MAX_PROOF_BYTES

    assert_error(STATE_PROOF_RESOURCE_LIMIT, validate, response)


def test_oversized_coinbase_is_a_resource_error_not_absence():
    response = valid_response()
    response['commitment']['coinbase'] = '00' * (MAX_COINBASE_BYTES + 1)

    assert_error(STATE_PROOF_RESOURCE_LIMIT, validate, response)


def test_oversized_merkle_branch_is_a_resource_error():
    response = valid_response()
    response['commitment']['tx_merkle']['merkle'] = [
        BRANCH_HASH] * (MAX_MERKLE_BRANCH_HASHES + 1)

    assert_error(STATE_PROOF_RESOURCE_LIMIT, validate, response)


def test_encoded_response_transport_boundary_is_enforced():
    response = valid_response()
    size = encoded_result_size(response)

    assert validate(
        copy.deepcopy(response), max_send=size + JSONRPC_ENVELOPE_RESERVE)
    assert_error(
        STATE_PROOF_RESOURCE_LIMIT, validate, response,
        max_send=size + JSONRPC_ENVELOPE_RESERVE - 1)


@pytest.mark.parametrize('payload,expected', [
    ({'code': -32601, 'message': 'Method not found'}, STATE_PROOF_UNSUPPORTED),
    ({'code': -10, 'message': 'Namecoin is downloading blocks...'},
     STATE_PROOF_UNAVAILABLE),
    ({'code': -1001, 'message': 'Commitment block is not on the active chain'},
     STATE_PROOF_REORG),
    ({'code': -1002, 'message': 'Commitment block is before NMC1 activation'},
     STATE_PROOF_PREACTIVATION),
    ({'code': -1003, 'message': 'Name undo data is unavailable or pruned'},
     STATE_PROOF_UNAVAILABLE),
    ({'code': -1004, 'message': 'Active state exceeds 1000000 names'},
     STATE_PROOF_RESOURCE_LIMIT),
    ({'code': -1005, 'message': 'Selected commitment left the active chain'},
     STATE_PROOF_REORG),
    ({'code': -8, 'message': 'NMC1 preactivation commitment'},
     STATE_PROOF_PREACTIVATION),
    ({'code': -8, 'message': 'block is not in active chain'}, STATE_PROOF_REORG),
    ({'code': -1, 'message': 'historical proof data unavailable (pruned)'},
     STATE_PROOF_UNAVAILABLE),
    ({'code': -1, 'message': 'proof exceeds resource limit'},
     STATE_PROOF_RESOURCE_LIMIT),
    ({'code': -1, 'message': 'I/O failure reading name tree'},
     STATE_PROOF_BACKEND_ERROR),
    ({'code': -5, 'message': 'name not found'}, STATE_PROOF_BACKEND_ERROR),
    ({'code': -8, 'message': 'failure',
      'data': {'reason': 'preactivation'}}, STATE_PROOF_PREACTIVATION),
    ({'code': STATE_PROOF_REORG, 'message': 'anything'}, STATE_PROOF_REORG),
    ({'message': 'missing code'}, STATE_PROOF_BACKEND_ERROR),
])
def test_daemon_failures_have_stable_non_absence_errors(payload, expected):
    error = map_state_proof_daemon_error(DaemonError(payload))

    assert isinstance(error, RPCError)
    assert error.code == expected


@pytest.mark.asyncio
async def test_daemon_invokes_real_rpc_with_explicit_null_or_pinned_hash():
    daemon = object.__new__(Daemon)
    daemon._send_single = mock.AsyncMock(return_value=valid_response())

    assert await daemon.getnamestateproof(NAME_HEX) == valid_response()
    daemon._send_single.assert_awaited_once_with(
        'getnamestateproof', (NAME_HEX, None))

    daemon._send_single.reset_mock()
    assert await daemon.getnamestateproof(NAME_HEX, COMMITMENT_HASH)
    daemon._send_single.assert_awaited_once_with(
        'getnamestateproof', (NAME_HEX, COMMITMENT_HASH))


@pytest.mark.asyncio
async def test_real_daemon_path_retains_workqueue_semaphore():
    daemon = object.__new__(Daemon)
    daemon.workqueue_semaphore = asyncio.Semaphore(1)
    daemon.current_url = lambda: 'http://127.0.0.1:8336/'
    daemon.init_retry = 0.01
    daemon.max_retry = 0.04
    active = 0
    max_active = 0

    class Response:
        headers = {'Content-Type': 'application/json'}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def json(self, loads):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.01)
            active -= 1
            return {'error': None, 'result': valid_response()}

    class Session:
        def post(self, _url, data):
            assert 'getnamestateproof' in data
            return Response()

    daemon.session = Session()
    results = await asyncio.gather(
        daemon.getnamestateproof(NAME_HEX, None),
        daemon.getnamestateproof(NAME_HEX, COMMITMENT_HASH))

    assert results == [valid_response(), valid_response()]
    assert max_active == 1
