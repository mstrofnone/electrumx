'''Pure helpers for paginated Namecoin name-value proofs.'''

import base64
import binascii
import json
from dataclasses import dataclass

from aiorpcx import RPCError


NAME_PROOF_PAGE_VERSION = 1
CURSOR_VERSION = 1
DEFAULT_MAX_ENTRIES = 20
HARD_MAX_ENTRIES = 100
DEFAULT_MAX_BYTES = 4_000_000
MAX_CURSOR_BYTES = 2048
MAX_SCANNED = 1024
MAX_ROWS = 128

# env.max_send covers the encoded JSON-RPC response, not just its result.
# Reserve space for the envelope, request ID and newline framing.  Oversized
# client-selected IDs remain protected by the transport's own backstop.
JSONRPC_ENVELOPE_RESERVE = 1024

MAX_HEIGHT = 2**32 - 1
MAX_TX_NUM = 2**40 - 1
MAX_ROW_HINT = 2**16 - 1

BAD_REQUEST = 1
INVALID_CURSOR = -32040
SNAPSHOT_REORGED = -32041
SNAPSHOT_UNSTABLE = -32042
ENTRY_TOO_LARGE = -32043
WORK_LIMIT = -32044

TERMINALS = {'history_end', 'expired_gap', 'checkpoint'}
CURSOR_FIELDS = {
    'v', 'genesis_hash', 'scripthash', 'cp_height', 'snapshot_height',
    'snapshot_hash', 'snapshot_tx_count', 'before_tx_num', 'row_hint',
}
ERROR_NAMES = {
    INVALID_CURSOR: 'invalid_cursor',
    SNAPSHOT_REORGED: 'snapshot_reorged',
    SNAPSHOT_UNSTABLE: 'snapshot_unstable',
    ENTRY_TOO_LARGE: 'entry_too_large',
    WORK_LIMIT: 'work_limit',
}


@dataclass(frozen=True, slots=True)
class NameProofOptions:
    cp_height: int
    cursor: str | None
    max_entries: int
    max_bytes: int


@dataclass(frozen=True, slots=True)
class NameProofCursor:
    genesis_hash: str
    scripthash: str
    cp_height: int
    snapshot_height: int
    snapshot_hash: str
    snapshot_tx_count: int
    before_tx_num: int
    row_hint: int

    def as_dict(self):
        return {
            'v': CURSOR_VERSION,
            'genesis_hash': self.genesis_hash,
            'scripthash': self.scripthash,
            'cp_height': self.cp_height,
            'snapshot_height': self.snapshot_height,
            'snapshot_hash': self.snapshot_hash,
            'snapshot_tx_count': self.snapshot_tx_count,
            'before_tx_num': self.before_tx_num,
            'row_hint': self.row_hint,
        }


def name_proof_error(code, *, cost=0):
    '''Return an application error; aiorpcx serializes code and message.'''
    return RPCError(code, ERROR_NAMES[code], cost=cost)


def result_body_allowance(max_send):
    '''Derive the advertised result-body cap from the transport allowance.'''
    if isinstance(max_send, bool) or not isinstance(max_send, int):
        raise ValueError('max_send must be an integer')
    allowance = max_send - JSONRPC_ENVELOPE_RESERVE
    if allowance <= 0:
        raise ValueError('max_send is too small for name proof pages')
    return allowance


def page_feature(max_send):
    hard_max_bytes = result_body_allowance(max_send)
    return {
        'version': NAME_PROOF_PAGE_VERSION,
        'cursor_version': CURSOR_VERSION,
        'default_max_entries': DEFAULT_MAX_ENTRIES,
        'hard_max_entries': HARD_MAX_ENTRIES,
        'default_max_bytes': min(DEFAULT_MAX_BYTES, hard_max_bytes),
        'hard_max_bytes': hard_max_bytes,
        'max_cursor_bytes': MAX_CURSOR_BYTES,
        'max_scanned': MAX_SCANNED,
        'max_rows': MAX_ROWS,
    }


def _is_integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def parse_options(options, *, hard_max_bytes):
    if options is None:
        options = {}
    if not isinstance(options, dict):
        raise RPCError(BAD_REQUEST, 'name proof options must be an object')
    allowed = {'cp_height', 'cursor', 'max_entries', 'max_bytes'}
    if set(options) - allowed:
        raise RPCError(BAD_REQUEST, 'unknown name proof option')

    cp_height = options.get('cp_height', 0)
    cursor = options.get('cursor')
    max_entries = options.get('max_entries', DEFAULT_MAX_ENTRIES)
    max_bytes = options.get(
        'max_bytes', min(DEFAULT_MAX_BYTES, hard_max_bytes))

    if not _is_integer(cp_height) or not 0 <= cp_height <= MAX_HEIGHT:
        raise RPCError(BAD_REQUEST, 'invalid cp_height')
    if cursor is not None and not isinstance(cursor, str):
        raise RPCError(BAD_REQUEST, 'cursor must be null or a string')
    try:
        cursor_size = len(cursor.encode('utf-8')) if cursor is not None else 0
    except UnicodeError as exc:
        raise name_proof_error(INVALID_CURSOR) from exc
    if cursor_size > MAX_CURSOR_BYTES:
        raise name_proof_error(INVALID_CURSOR)
    if (not _is_integer(max_entries)
            or not 1 <= max_entries <= HARD_MAX_ENTRIES):
        raise RPCError(BAD_REQUEST, 'invalid max_entries')
    if (not _is_integer(max_bytes)
            or not 1 <= max_bytes <= hard_max_bytes):
        raise RPCError(BAD_REQUEST, 'invalid max_bytes')
    return NameProofOptions(cp_height, cursor, max_entries, max_bytes)


def encode_cursor(cursor):
    raw = json.dumps(
        cursor.as_dict(), sort_keys=True, separators=(',', ':')).encode('utf-8')
    encoded = base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')
    if len(encoded.encode('ascii')) > MAX_CURSOR_BYTES:
        raise ValueError('canonical cursor exceeds size limit')
    return encoded


def _invalid_json_constant(_value):
    raise ValueError('non-finite JSON number')


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate cursor field')
        result[key] = value
    return result


def _valid_lower_hash(value):
    return (isinstance(value, str) and len(value) == 64
            and all(char in '0123456789abcdef' for char in value))


def decode_cursor(encoded, *, genesis_hash, scripthash, cp_height):
    '''Decode a canonical cursor and bind it to this exact request.'''
    try:
        if not isinstance(encoded, str) or not encoded:
            raise ValueError('empty cursor')
        encoded_bytes = encoded.encode('ascii')
        if len(encoded_bytes) > MAX_CURSOR_BYTES:
            raise ValueError('overlong cursor')
        if '=' in encoded or len(encoded_bytes) % 4 == 1:
            raise ValueError('noncanonical base64url')
        raw = base64.b64decode(
            encoded_bytes + b'=' * (-len(encoded_bytes) % 4),
            altchars=b'-_', validate=True)
        text = raw.decode('utf-8')
        value = json.loads(
            text, object_pairs_hook=_unique_object,
            parse_constant=_invalid_json_constant)
        if not isinstance(value, dict) or set(value) != CURSOR_FIELDS:
            raise ValueError('wrong cursor fields')
        canonical = json.dumps(
            value, sort_keys=True, separators=(',', ':')).encode('utf-8')
        if canonical != raw or encode_cursor(NameProofCursor(
                genesis_hash=value['genesis_hash'],
                scripthash=value['scripthash'],
                cp_height=value['cp_height'],
                snapshot_height=value['snapshot_height'],
                snapshot_hash=value['snapshot_hash'],
                snapshot_tx_count=value['snapshot_tx_count'],
                before_tx_num=value['before_tx_num'],
                row_hint=value['row_hint'])) != encoded:
            raise ValueError('noncanonical cursor')

        integer_fields = (
            'v', 'cp_height', 'snapshot_height', 'snapshot_tx_count',
            'before_tx_num', 'row_hint',
        )
        if any(not _is_integer(value[field]) for field in integer_fields):
            raise ValueError('invalid cursor integer')
        if value['v'] != CURSOR_VERSION:
            raise ValueError('wrong cursor version')
        if value['genesis_hash'] != genesis_hash:
            raise ValueError('wrong network')
        if value['scripthash'] != scripthash:
            raise ValueError('wrong scripthash')
        if value['cp_height'] != cp_height:
            raise ValueError('checkpoint changed')
        if not _valid_lower_hash(value['snapshot_hash']):
            raise ValueError('invalid snapshot hash')
        if not 0 <= value['cp_height'] <= value['snapshot_height'] <= MAX_HEIGHT:
            raise ValueError('invalid snapshot height')
        if not 1 <= value['snapshot_tx_count'] <= MAX_TX_NUM:
            raise ValueError('invalid snapshot transaction count')
        if not 1 <= value['before_tx_num'] <= value['snapshot_tx_count']:
            raise ValueError('invalid transaction position')
        if not 0 <= value['row_hint'] <= MAX_ROW_HINT:
            raise ValueError('invalid row hint')
        return NameProofCursor(
            genesis_hash=value['genesis_hash'],
            scripthash=value['scripthash'],
            cp_height=value['cp_height'],
            snapshot_height=value['snapshot_height'],
            snapshot_hash=value['snapshot_hash'],
            snapshot_tx_count=value['snapshot_tx_count'],
            before_tx_num=value['before_tx_num'],
            row_hint=value['row_hint'],
        )
    except (ValueError, TypeError, UnicodeError, binascii.Error,
            RecursionError) as exc:
        raise name_proof_error(INVALID_CURSOR) from exc


def encoded_result_size(result):
    return len(json.dumps(result).encode())


def make_page(
        scripthash, cp_height, request_cursor, snapshot, updates, *,
        complete, terminal, next_cursor,
):
    '''Construct and validate the exact page response and its invariants.'''
    if not isinstance(complete, bool):
        raise ValueError('complete must be a boolean')
    if complete:
        valid_completion = next_cursor is None and terminal in TERMINALS
    else:
        valid_completion = terminal is None and (
            isinstance(next_cursor, str) and bool(next_cursor))
    if not valid_completion:
        raise ValueError('inconsistent page completion fields')

    if not updates:
        empty_history_end = (
            complete and terminal == 'history_end' and request_cursor is None)
        empty_expiration = (
            complete and terminal == 'expired_gap' and request_cursor is not None)
        if not (empty_history_end or empty_expiration):
            raise ValueError('invalid empty terminal page')

    return {
        'version': NAME_PROOF_PAGE_VERSION,
        'scripthash': scripthash,
        'cp_height': cp_height,
        'cursor': request_cursor,
        'snapshot': {
            'height': snapshot[0],
            'block_hash': snapshot[1],
        },
        'updates': updates,
        'complete': complete,
        'terminal': terminal,
        'next_cursor': next_cursor,
    }
