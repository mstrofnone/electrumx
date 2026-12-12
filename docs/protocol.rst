Electrum Protocol
=================

See rendered `protocol docs here <https://electrum-protocol.readthedocs.io/>`_,

and `git repository here <https://github.com/spesmilo/electrum-protocol>`_.

Namecoin name-value proof extension
===================================

The Namecoin session class additionally supports
``blockchain.name.get_value_proof(scripthash, cp_height)`` at protocol
1.4.3 and later.  *scripthash* identifies the name and *cp_height* is an
optional checkpoint height.

The result maps that script hash to transaction and Merkle-proof data for
confirmed transactions associated with the name, from the most recent update
backwards.  The list stops at the registration transaction, an expired update
chain, or a checkpointed transaction, whichever is encountered first.  It does
not include mempool transactions.

An older update is omitted when the difference between its height and the next
newer update's height reaches or exceeds the name expiration depth at the newer
update's height.  Thus a gap exactly equal to the applicable expiration depth
is already expired.  Mainnet and testnet use the historical height-dependent
depths; regtest uses its constant depth.

For each update, the server obtains the block hash from its header database and
passes it as the block-hash argument to the daemon's ``getrawtransaction``
RPC.  Arbitrary historical name updates therefore do not require ``txindex``;
the daemon must still be able to retrieve the referenced blocks.  The
transaction Merkle proof independently binds the transaction to its indexed
height.  A checkpointed entry also includes a header proof.

The result proves inclusion of the returned transactions and their update
chain.  It does not by itself prove a latest value or the nonexistence of a
name.  Clients must validate the raw name operations, update ordering,
expiration boundary, and all proofs against one authenticated chain view.

Servers enforce an update-count limit and a cumulative encoded-result byte
budget.  A proof that exceeds either limit is rejected with an explicit RPC
error; the server does not silently truncate the update chain.  The byte budget
is checked before each update's backend expansion and again as its raw
transaction and proof data become available.


Paginated name-value proofs
---------------------------

Servers implementing pagination retain
``blockchain.name.get_value_proof`` unchanged and additionally register
``blockchain.name.get_value_proof_page(scripthash, options)`` at protocol
1.4.3 and later.  Negotiated protocol version alone is not sufficient:
clients must also require the following namespaced object in
``server.features``::

   "namecoin_name_value_proof_page": {
     "version": 1,
     "cursor_version": 1,
     "default_max_entries": 20,
     "hard_max_entries": 100,
     "default_max_bytes": 4000000,
     "hard_max_bytes": 9998976,
     "max_cursor_bytes": 2048,
     "max_scanned": 1024,
     "max_rows": 128
   }

The byte values above are illustrative for a 10,000,000-byte
:envvar:`MAX_SEND`, not fixed protocol constants.  The server derives
``hard_max_bytes`` from its actual transport allowance and reserves 1,024
bytes for the JSON-RPC envelope.  ``default_max_bytes`` is the smaller of
4,000,000 and that hard cap.  Unknown generic feature keys are preserved.
Clients must strictly validate this extension object and must not infer the
method merely from a nominally newer Electrum protocol version.

The request has exactly four optional fields in *options*:

``cp_height``
   A nonnegative integer checkpoint height, defaulting to zero.  It may not
   exceed the pinned snapshot height.
``cursor``
   ``null`` for the first page, or the exact opaque ``next_cursor`` string
   returned by the preceding page.
``max_entries``
   An integer from 1 through 100, defaulting to 20.
``max_bytes``
   A positive integer no greater than the advertised ``hard_max_bytes``,
   defaulting to the advertised ``default_max_bytes``.

Unknown option fields, booleans or floats used as integers, invalid script
hashes, and invalid bounds are rejected before backend history work.  Entry
and byte budgets may change between pages.  A cursor instead fixes the name,
network, checkpoint, snapshot and transaction position.

Every result has exactly these fields:

``version``
   The integer 1.
``scripthash`` and ``cp_height``
   The request binding, repeated unchanged on every page.
``cursor``
   The exact request cursor, or ``null`` on the first page.
``snapshot``
   Exactly ``{height, block_hash}`` for the pinned indexed-chain snapshot.
``updates``
   Zero or more whole entries in decreasing transaction order.  Each entry
   has the legacy ``height``, ``tx`` and ``tx_merkle`` fields, plus the
   legacy checkpoint ``header`` field when applicable.  Mempool entries,
   partial entries and silently skipped entries are not permitted.
``complete``, ``terminal`` and ``next_cursor``
   A nonfinal page has ``complete=false``, ``terminal=null`` and a nonempty
   ``next_cursor``.  A final page has ``complete=true``,
   ``next_cursor=null`` and one of ``history_end``, ``expired_gap`` or
   ``checkpoint``.

Every nonfinal page contains at least one update.  An empty update list is
valid only on a first final ``history_end`` page or a continuation final
``expired_gap`` page.  The former retains only the legacy server-purported
absence behavior.  The latter marks an expiration boundary after earlier
pages; it is not absence and does not relax FIRSTUPDATE/checkpoint anchor
verification.  Empty checkpoint pages, empty first-page expiration pages,
and empty continuation ``history_end`` pages are malformed.

The server measures the encoded result after each stage of entry expansion.
If the first entry cannot fit, it returns ``entry_too_large``.  If a later
entry cannot fit, the response contains only the preceding whole entries
and remains nonfinal; its cursor resumes before the entry that did not fit.
No proof or update is truncated to satisfy a budget.

Snapshots, cursors and work limits
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The first request atomically captures the indexed height, canonical block
hash and cumulative transaction count.  Only transactions strictly below
that count are eligible.  Chain extension is allowed while later pages are
fetched, but a reorg at or below the snapshot invalidates the operation.
The snapshot is validated around history resolution and again before a page
is returned.  Transaction retrieval remains scoped to the indexed block
hash at each update height.

A version 1 cursor is unpadded base64url of canonical, sorted, whitespace-free
UTF-8 JSON, limited to 2,048 encoded bytes.  It binds the genesis hash,
script hash, checkpoint, snapshot height/hash/transaction count, exclusive
``before_tx_num`` position and a storage-row hint.  It is unsigned and is
not an authentication mechanism.  Noncanonical encodings, unknown fields,
wrong network/name/checkpoint bindings, invalid ranges and excessive
integers are rejected.  A row hint is only an optimization: stale hints and
compaction-triggered row renumbering fall back to a bounded reverse search.

History lookup examines at most 1,024 candidate entries and 128 packed rows.
Reaching either work cap returns ``work_limit``; it never means history
exhaustion.  Clients may retry deterministically, but must not convert this
or any backend, snapshot, timeout or cancellation outcome into absence.

Application errors use code 1 for malformed requests and the following
JSON-RPC error codes and messages:

===============  =====================
Code             Message
===============  =====================
-32040           ``invalid_cursor``
-32041           ``snapshot_reorged``
-32042           ``snapshot_unstable``
-32043           ``entry_too_large``
-32044           ``work_limit``
===============  =====================

A transport-complete sequence proves only inclusion and adjacent name-update
linkage through the server-selected terminal at its snapshot.  It does not
prove a latest value, complete current history, active-state absence, or
censorship resistance.  Clients must verify every raw transaction, Merkle
proof, same-block transaction position, name-outpoint link, expiration rule
and checkpoint/FIRSTUPDATE anchor against one authenticated header-chain
view.  The original monolithic method, including its explicit 100-entry and
byte-limit failures, remains available and unchanged.
