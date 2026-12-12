import pytest
from aiorpcx import (
    JSONRPCv2, RPCError, RPCSession, connect_rs, handler_invocation, serve_rs,
)

from electrumx.server.session import BAD_REQUEST
from tests.server.test_name_proof_session import (
    SCRIPT_HASH, make_items, make_session, txid,
)


class WireSession(RPCSession):
    """Minimal aiorpcx transport around the real ElectrumX handler table."""

    def __init__(self, transport, backend=None):
        super().__init__(transport)
        self.backend = backend

    async def handle_request(self, request):
        handler = self.backend.request_handlers.get(request.method)
        if handler is None:
            raise RPCError(JSONRPCv2.METHOD_NOT_FOUND, 'method not found')
        return await handler_invocation(handler, request)()


@pytest.mark.asyncio
async def test_loopback_wire_pages_errors_and_legacy_shape():
    items = make_items([105, 104, 103, 102, 101])
    backend, db = make_session(items, snapshot_height=120)
    backend.set_request_handlers((1, 4, 3))
    backend.session_mgr.limited_history.return_value = (
        [(items[-1].tx_hash, items[-1].height)], 0.25)

    server = await serve_rs(
        lambda transport: WireSession(transport, backend), '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    try:
        async with connect_rs(
                '127.0.0.1', port, session_factory=WireSession) as client:
            pages = []
            cursor = None
            while True:
                options = {'cursor': cursor, 'max_entries': 2}
                page = await client.send_request(
                    'blockchain.name.get_value_proof_page',
                    [SCRIPT_HASH, options])
                assert page['cursor'] == cursor
                pages.append(page)
                if page['complete']:
                    break
                cursor = page['next_cursor']

            assert [len(page['updates']) for page in pages] == [2, 2, 1]
            assert [update['tx'] for page in pages
                    for update in page['updates']] == [
                        'raw-' + txid(item) for item in items]
            assert pages[-1]['terminal'] == 'history_end'
            assert pages[-1]['next_cursor'] is None
            assert all(page['snapshot'] == pages[0]['snapshot']
                       for page in pages)

            capture_count = db.capture_name_proof_snapshot.call_count
            with pytest.raises(RPCError) as exc_info:
                await client.send_request(
                    'blockchain.name.get_value_proof_page',
                    [SCRIPT_HASH, {'unknown': True}])
            assert exc_info.value.code == BAD_REQUEST == 1
            assert db.capture_name_proof_snapshot.call_count == capture_count

            legacy = await client.send_request(
                'blockchain.name.get_value_proof', [SCRIPT_HASH, 0])
            assert legacy == {SCRIPT_HASH: [{
                'height': items[-1].height,
                'tx': 'raw-' + txid(items[-1]),
                'tx_merkle': {
                    'merkle': [txid(items[-1])],
                    'pos': 0,
                },
            }]}
    finally:
        server.close()
        await server.wait_closed()
