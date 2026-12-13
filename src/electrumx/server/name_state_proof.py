'''Pure validation helpers for Core-backed Namecoin state proofs.'''

from aiorpcx import RPCError

from electrumx.server.name_proof import (
    JSONRPC_ENVELOPE_RESERVE, MAX_HEIGHT, encoded_result_size,
    result_body_allowance,
)


NAME_STATE_PROOF_VERSION = 1
NAME_STATE_PROOF_FORMAT = 'nmc-radix-v1'
MAX_NAME_BYTES = 255
MAX_PROOF_BYTES = 1_048_576
MAX_COINBASE_BYTES = 4_000_000
MAX_MERKLE_BRANCH_HASHES = 64
MIN_PROOF_BYTES = 4

BAD_REQUEST = 1
STATE_PROOF_UNSUPPORTED = -32050
STATE_PROOF_PREACTIVATION = -32051
STATE_PROOF_REORG = -32052
STATE_PROOF_UNAVAILABLE = -32053
STATE_PROOF_INVALID_RESPONSE = -32054
STATE_PROOF_RESOURCE_LIMIT = -32055
STATE_PROOF_BACKEND_ERROR = -32056

STATE_PROOF_ERROR_NAMES = {
    STATE_PROOF_UNSUPPORTED: 'state_proof_unsupported',
    STATE_PROOF_PREACTIVATION: 'state_proof_preactivation',
    STATE_PROOF_REORG: 'state_proof_reorg',
    STATE_PROOF_UNAVAILABLE: 'state_proof_unavailable',
    STATE_PROOF_INVALID_RESPONSE: 'state_proof_invalid_response',
    STATE_PROOF_RESOURCE_LIMIT: 'state_proof_resource_limit',
    STATE_PROOF_BACKEND_ERROR: 'state_proof_backend_error',
}

_RESPONSE_FIELDS = {'version', 'name_hex', 'state', 'commitment', 'proof'}
_STATE_FIELDS = {'height', 'block_hash'}
_COMMITMENT_FIELDS = {'height', 'block_hash', 'coinbase', 'tx_merkle'}
_MERKLE_FIELDS = {'merkle', 'pos'}
_PROOF_FIELDS = {'format', 'bytes'}
_LOWER_HEX = frozenset('0123456789abcdef')


def state_proof_error(code):
    '''Return a stable application error; none of these denotes absence.'''
    return RPCError(code, STATE_PROOF_ERROR_NAMES[code])


def state_proof_feature():
    return {
        'version': NAME_STATE_PROOF_VERSION,
        'proof_format': NAME_STATE_PROOF_FORMAT,
        'max_proof_bytes': MAX_PROOF_BYTES,
    }


def _is_integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_lower_hex(value, *, length=None):
    return (isinstance(value, str)
            and (length is None or len(value) == length)
            and len(value) % 2 == 0
            and all(char in _LOWER_HEX for char in value))


def _is_hash(value):
    return _is_lower_hex(value, length=64)


def validate_state_proof_request(name_hex, commitment_block_hash=None):
    '''Validate arguments before any daemon or indexed-chain work.'''
    if (not name_hex or not _is_lower_hex(name_hex)
            or len(name_hex) // 2 > MAX_NAME_BYTES):
        raise RPCError(
            BAD_REQUEST,
            'name_hex must be nonempty canonical hex for at most 255 bytes')
    if commitment_block_hash is not None and not _is_hash(commitment_block_hash):
        raise RPCError(
            BAD_REQUEST, 'commitment_block_hash must be null or a 32-byte lowercase hash')
    return name_hex, commitment_block_hash


def _invalid_response():
    raise state_proof_error(STATE_PROOF_INVALID_RESPONSE)


def _resource_limit():
    raise state_proof_error(STATE_PROOF_RESOURCE_LIMIT)


def _exact_object(value, fields):
    if not isinstance(value, dict) or set(value) != fields:
        _invalid_response()
    return value


def _response_hash(value):
    if not _is_hash(value):
        _invalid_response()
    return value


def _response_hex(value, *, max_bytes, min_bytes=0):
    if not _is_lower_hex(value):
        _invalid_response()
    size = len(value) // 2
    if size > max_bytes:
        _resource_limit()
    if size < min_bytes:
        _invalid_response()
    return value


def validate_state_proof_response(
        response, *, name_hex, commitment_block_hash, max_send):
    '''Strictly validate and copy Core's exact state-proof response envelope.'''
    _exact_object(response, _RESPONSE_FIELDS)
    if (not _is_integer(response['version'])
            or response['version'] != NAME_STATE_PROOF_VERSION):
        _invalid_response()
    if response['name_hex'] != name_hex or not _is_lower_hex(response['name_hex']):
        _invalid_response()

    state = _exact_object(response['state'], _STATE_FIELDS)
    commitment = _exact_object(response['commitment'], _COMMITMENT_FIELDS)
    state_height = state['height']
    commitment_height = commitment['height']
    if (not _is_integer(state_height) or not 0 <= state_height <= MAX_HEIGHT
            or not _is_integer(commitment_height)
            or not 1 <= commitment_height <= MAX_HEIGHT
            or commitment_height != state_height + 1):
        _invalid_response()
    state_hash = _response_hash(state['block_hash'])
    commitment_hash = _response_hash(commitment['block_hash'])
    if (commitment_block_hash is not None
            and commitment_hash != commitment_block_hash):
        _invalid_response()

    coinbase = _response_hex(
        commitment['coinbase'], min_bytes=1, max_bytes=MAX_COINBASE_BYTES)
    tx_merkle = _exact_object(commitment['tx_merkle'], _MERKLE_FIELDS)
    if not _is_integer(tx_merkle['pos']) or tx_merkle['pos'] != 0:
        _invalid_response()
    merkle = tx_merkle['merkle']
    if not isinstance(merkle, list):
        _invalid_response()
    if len(merkle) > MAX_MERKLE_BRANCH_HASHES:
        _resource_limit()
    for branch_hash in merkle:
        _response_hash(branch_hash)

    proof = _exact_object(response['proof'], _PROOF_FIELDS)
    if proof['format'] != NAME_STATE_PROOF_FORMAT:
        _invalid_response()
    proof_bytes = _response_hex(
        proof['bytes'], min_bytes=MIN_PROOF_BYTES, max_bytes=MAX_PROOF_BYTES)
    # radix-v1 starts with its own one-byte encoding version.
    if not proof_bytes.startswith('01'):
        _invalid_response()

    result = {
        'version': response['version'],
        'name_hex': response['name_hex'],
        'state': {
            'height': state_height,
            'block_hash': state_hash,
        },
        'commitment': {
            'height': commitment_height,
            'block_hash': commitment_hash,
            'coinbase': coinbase,
            'tx_merkle': {'merkle': list(merkle), 'pos': 0},
        },
        'proof': {
            'format': proof['format'],
            'bytes': proof_bytes,
        },
    }
    if encoded_result_size(result) > result_body_allowance(max_send):
        _resource_limit()
    return result


def map_state_proof_daemon_error(error):
    '''Map Core's typed failure to an application error, never to absence.'''
    payload = error.args[0] if error.args else None
    if not isinstance(payload, dict):
        return state_proof_error(STATE_PROOF_BACKEND_ERROR)
    code = payload.get('code')
    # Namecoin Core's stable NMC1 codes are authoritative; message matching
    # below is only a compatibility fallback for older/mock daemon errors.
    core_errors = {
        -32601: STATE_PROOF_UNSUPPORTED,
        -10: STATE_PROOF_UNAVAILABLE,  # initial block download
        -1001: STATE_PROOF_REORG,  # noncanonical commitment
        -1002: STATE_PROOF_PREACTIVATION,
        -1003: STATE_PROOF_UNAVAILABLE,
        -1004: STATE_PROOF_RESOURCE_LIMIT,  # work/proof limit
        -1005: STATE_PROOF_REORG,
    }
    if code in core_errors:
        return state_proof_error(core_errors[code])
    if code in STATE_PROOF_ERROR_NAMES:
        return state_proof_error(code)

    message = payload.get('message')
    data = payload.get('data')
    reason = data.get('reason') if isinstance(data, dict) else None
    text = ' '.join(
        part.lower() for part in (reason, message) if isinstance(part, str))

    if any(token in text for token in (
            'method not found', 'unknown method', 'unsupported', 'not supported')):
        mapped = STATE_PROOF_UNSUPPORTED
    elif any(token in text for token in (
            'preactivation', 'pre-activation', 'before activation',
            'not activated', 'not active', 'activation height')):
        mapped = STATE_PROOF_PREACTIVATION
    elif any(token in text for token in (
            'resource limit', 'resource_limit', 'too large', 'size limit',
            'work limit', 'proof limit')):
        mapped = STATE_PROOF_RESOURCE_LIMIT
    elif any(token in text for token in (
            'pruned', 'unavailable', 'not available', 'missing historical',
            'proof data missing', 'not fully downloaded', 'not found on disk')):
        mapped = STATE_PROOF_UNAVAILABLE
    elif any(token in text for token in (
            'noncanonical', 'non-canonical', 'not canonical',
            'not in active chain', 'not on active chain', 'not in main chain',
            'not on main chain', 'reorg', 'stale commitment', 'stale block',
            'unknown block', 'block not found')):
        mapped = STATE_PROOF_REORG
    else:
        mapped = STATE_PROOF_BACKEND_ERROR
    return state_proof_error(mapped)


__all__ = [
    'JSONRPC_ENVELOPE_RESERVE', 'MAX_COINBASE_BYTES', 'MAX_NAME_BYTES',
    'MAX_PROOF_BYTES', 'NAME_STATE_PROOF_FORMAT', 'NAME_STATE_PROOF_VERSION',
    'STATE_PROOF_BACKEND_ERROR', 'STATE_PROOF_INVALID_RESPONSE',
    'STATE_PROOF_PREACTIVATION', 'STATE_PROOF_REORG',
    'STATE_PROOF_RESOURCE_LIMIT', 'STATE_PROOF_UNAVAILABLE',
    'STATE_PROOF_UNSUPPORTED', 'map_state_proof_daemon_error',
    'state_proof_error', 'state_proof_feature', 'validate_state_proof_request',
    'validate_state_proof_response',
]
