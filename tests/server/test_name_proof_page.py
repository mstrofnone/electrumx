import base64
import json
import random

import pytest
from aiorpcx import JSONRPCAutoDetect, RPCError

from electrumx.server import name_proof
from electrumx.server.name_proof import (
    NameProofCursor, decode_cursor, encode_cursor, make_page, parse_options,
)


GENESIS = '01' * 32
SCRIPT_HASH = 'ab' * 32
SNAPSHOT_HASH = 'cd' * 32


def cursor(**changes):
    values = {
        'genesis_hash': GENESIS,
        'scripthash': SCRIPT_HASH,
        'cp_height': 100,
        'snapshot_height': 200,
        'snapshot_hash': SNAPSHOT_HASH,
        'snapshot_tx_count': 500,
        'before_tx_num': 450,
        'row_hint': 17,
    }
    values.update(changes)
    return NameProofCursor(**values)


def decode(encoded):
    return decode_cursor(
        encoded, genesis_hash=GENESIS, scripthash=SCRIPT_HASH, cp_height=100)


def encode_raw(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def assert_error(code, callable_, *args, **kwargs):
    with pytest.raises(RPCError) as exc_info:
        callable_(*args, **kwargs)
    assert exc_info.value.code == code


def test_feature_caps_derive_from_actual_transport_allowance():
    feature = name_proof.page_feature(10_000_000)

    assert feature == {
        'version': 1,
        'cursor_version': 1,
        'default_max_entries': 20,
        'hard_max_entries': 100,
        'default_max_bytes': 4_000_000,
        'hard_max_bytes': 10_000_000 - name_proof.JSONRPC_ENVELOPE_RESERVE,
        'max_cursor_bytes': 2048,
        'max_scanned': 1024,
        'max_rows': 128,
    }
    small = name_proof.page_feature(5000)
    assert small['hard_max_bytes'] == 5000 - name_proof.JSONRPC_ENVELOPE_RESERVE
    assert small['default_max_bytes'] == small['hard_max_bytes']
    with pytest.raises(ValueError):
        name_proof.result_body_allowance(name_proof.JSONRPC_ENVELOPE_RESERVE)


def test_options_defaults_and_custom_budgets():
    assert parse_options({}, hard_max_bytes=5_000_000) == (
        name_proof.NameProofOptions(0, None, 20, 4_000_000))
    assert parse_options({
        'cp_height': 100,
        'cursor': 'cursor',
        'max_entries': 100,
        'max_bytes': 12345,
    }, hard_max_bytes=5_000_000) == (
        name_proof.NameProofOptions(100, 'cursor', 100, 12345))
    assert parse_options({}, hard_max_bytes=1000).max_bytes == 1000
    assert parse_options(None, hard_max_bytes=1000).cursor is None


@pytest.mark.parametrize('options', [
    [], True, 1, 'options',
    {'unknown': 1},
    {'cp_height': True}, {'cp_height': 1.0}, {'cp_height': -1},
    {'cursor': 1}, {'cursor': False},
    {'max_entries': True}, {'max_entries': 1.0}, {'max_entries': 0},
    {'max_entries': 101},
    {'max_bytes': True}, {'max_bytes': 1.0}, {'max_bytes': 0},
    {'max_bytes': -1}, {'max_bytes': 5001},
])
def test_options_reject_malformed_arguments(options):
    assert_error(1, parse_options, options, hard_max_bytes=5000)


def test_overlong_and_non_utf8_cursors_are_invalid_cursor():
    assert_error(-32040, parse_options, {'cursor': 'x' * 2049},
                 hard_max_bytes=5000)
    assert_error(-32040, parse_options, {'cursor': '\ud800'},
                 hard_max_bytes=5000)


def test_cursor_round_trip_is_canonical_unpadded_base64url():
    original = cursor()

    encoded = encode_cursor(original)
    raw = base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4))

    assert '=' not in encoded
    assert raw == json.dumps(
        original.as_dict(), sort_keys=True, separators=(',', ':')).encode()
    assert decode(encoded) == original


@pytest.mark.parametrize('transform', [
    lambda value: value + '=',
    lambda value: value + '==',
    lambda value: '',
    lambda value: 'a',
    lambda value: '!' + value[1:],
    lambda value: value[:-1] + '+',
])
def test_cursor_rejects_noncanonical_base64(transform):
    assert_error(-32040, decode, transform(encode_cursor(cursor())))


@pytest.mark.parametrize('raw_factory', [
    lambda value: json.dumps(value).encode(),
    lambda value: json.dumps(value, sort_keys=True).encode(),
    lambda value: json.dumps(
        value, sort_keys=True, separators=(',', ':')).encode() + b'{}',
    lambda value: b'\xff',
    lambda value: b'[' * 1100 + b']' * 1100,
    lambda value: json.dumps(
        value, sort_keys=True, separators=(',', ':')).encode()[:-1] + b',"v":1}',
])
def test_cursor_rejects_noncanonical_json(raw_factory):
    value = cursor().as_dict()

    assert_error(-32040, decode, encode_raw(raw_factory(value)))


@pytest.mark.parametrize('field,value', [
    ('v', 0), ('v', 2), ('v', True), ('v', 1.0),
    ('genesis_hash', '00' * 32), ('genesis_hash', None),
    ('scripthash', '00' * 32), ('scripthash', None),
    ('cp_height', 99), ('cp_height', -1), ('cp_height', True),
    ('snapshot_height', 99), ('snapshot_height', 2**32),
    ('snapshot_hash', 'CD' * 32), ('snapshot_hash', 'x' * 64),
    ('snapshot_tx_count', 0), ('snapshot_tx_count', 2**40),
    ('snapshot_tx_count', 10**100),
    ('before_tx_num', 0), ('before_tx_num', 501),
    ('before_tx_num', True),
    ('row_hint', -1), ('row_hint', 65536), ('row_hint', False),
])
def test_cursor_rejects_invalid_fields_and_bindings(field, value):
    values = cursor().as_dict()
    values[field] = value
    raw = json.dumps(values, sort_keys=True, separators=(',', ':')).encode()

    assert_error(-32040, decode, encode_raw(raw))


def test_cursor_rejects_unknown_missing_and_duplicate_fields():
    unknown = cursor().as_dict()
    unknown['extra'] = 1
    missing = cursor().as_dict()
    del missing['row_hint']
    duplicate = json.dumps(
        cursor().as_dict(), sort_keys=True, separators=(',', ':'))
    duplicate = duplicate.replace('"v":1', '"v":1,"v":1')

    for raw in (
            json.dumps(unknown, sort_keys=True, separators=(',', ':')).encode(),
            json.dumps(missing, sort_keys=True, separators=(',', ':')).encode(),
            duplicate.encode()):
        assert_error(-32040, decode, encode_raw(raw))


def test_cursor_field_fuzz_never_escapes_as_another_error():
    rng = random.Random(712367)
    for _ in range(300):
        raw = bytes(rng.randrange(256) for _ in range(rng.randrange(100)))
        assert_error(-32040, decode, encode_raw(raw))
    for _ in range(300):
        value = ''.join(chr(rng.randrange(32, 127))
                        for _ in range(rng.randrange(80)))
        assert_error(-32040, decode, value)


def test_largest_bounded_cursor_remains_below_wire_ceiling():
    largest = cursor(
        cp_height=2**32 - 1,
        snapshot_height=2**32 - 1,
        snapshot_tx_count=2**40 - 1,
        before_tx_num=2**40 - 1,
        row_hint=2**16 - 1,
    )

    assert len(encode_cursor(largest).encode()) <= name_proof.MAX_CURSOR_BYTES


def page_for(updates, *, complete, terminal, next_cursor, request_cursor=None):
    return make_page(
        SCRIPT_HASH, 100, request_cursor, (200, SNAPSHOT_HASH), updates,
        complete=complete, terminal=terminal, next_cursor=next_cursor)


def test_page_shape_and_json_size_exact_boundary():
    update = {'height': 200, 'tx': '00', 'tx_merkle': {'merkle': [], 'pos': 0}}
    page = page_for(
        [update], complete=True, terminal='history_end', next_cursor=None)

    assert set(page) == {
        'version', 'scripthash', 'cp_height', 'cursor', 'snapshot',
        'updates', 'complete', 'terminal', 'next_cursor',
    }
    assert set(page['snapshot']) == {'height', 'block_hash'}
    size = name_proof.encoded_result_size(page)
    assert size == len(json.dumps(page).encode())
    assert size <= size
    assert size > size - 1


def test_only_two_empty_page_forms_are_valid():
    first_empty = page_for(
        [], complete=True, terminal='history_end', next_cursor=None)
    continuation_empty = page_for(
        [], complete=True, terminal='expired_gap', next_cursor=None,
        request_cursor='continuation')
    assert first_empty['updates'] == []
    assert continuation_empty['updates'] == []

    for request_cursor, terminal in (
            (None, 'expired_gap'),
            (None, 'checkpoint'),
            ('continuation', 'history_end'),
            ('continuation', 'checkpoint'),
    ):
        with pytest.raises(ValueError):
            page_for([], complete=True, terminal=terminal,
                     next_cursor=None, request_cursor=request_cursor)
    with pytest.raises(ValueError):
        page_for([], complete=False, terminal=None, next_cursor='next')


def test_page_completion_invariants_are_strict():
    update = {'height': 1}
    for complete, terminal, next_cursor in (
            (True, None, None),
            (True, 'history_end', 'next'),
            (True, 'unknown', None),
            (False, 'history_end', 'next'),
            (False, None, None),
            (False, None, ''),
            (1, 'history_end', None),
    ):
        with pytest.raises(ValueError):
            page_for([update], complete=complete, terminal=terminal,
                     next_cursor=next_cursor)


def test_custom_application_errors_have_verified_wire_codes_and_no_data():
    for code, name in name_proof.ERROR_NAMES.items():
        error = name_proof.name_proof_error(code)
        message = JSONRPCAutoDetect.response_message(error, 7)
        payload = json.loads(message)

        assert payload == {
            'jsonrpc': '2.0',
            'error': {'code': code, 'message': name},
            'id': 7,
        }
        assert 'data' not in payload['error']
