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
