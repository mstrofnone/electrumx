Namecoin SPV production source
==============================

Supported public branch
-----------------------

The ``master`` branch of ``mstrofnone/electrumx`` is the supported public
source line for the Namecoin name-value proof work.  It contains the reviewed
production implementation at commit
``f823311dacc5d1bb682fa59c08ac81550a5d97c2`` (``Bound name proof response
work and size``).  The publication commit immediately after that revision adds
operator documentation only; it does not change server code or tests.

To inspect or deploy the exact reviewed implementation, check out that full
commit ID rather than a moving branch::

   git clone https://github.com/mstrofnone/electrumx.git
   cd electrumx
   git checkout f823311dacc5d1bb682fa59c08ac81550a5d97c2
   git rev-parse HEAD

The final command must print::

   f823311dacc5d1bb682fa59c08ac81550a5d97c2

Use ``master`` when following subsequent reviewed fixes and documentation.
Do not substitute ``protocol-1.4.3-v1`` or
``feat/name-value-proof-serving`` for the production source.  Those refs retain
older backport and development history for comparison, not the current
supported deployment branch.

Protocol and backend requirements
---------------------------------

The Namecoin session class negotiates
``blockchain.name.get_value_proof(scripthash, cp_height)`` at Electrum
protocol 1.4.3 and later.  It returns confirmed transactions and Merkle proofs
from the newest name update backwards, stopping at registration, expiration,
or the requested checkpoint.  See the Electrum protocol document for the wire
contract.

Historical name transactions are fetched with block-scoped
``getrawtransaction`` calls.  This does not require Namecoin Core ``txindex``,
but the daemon must still be able to retrieve every referenced block.  Normal
ElectrumX database, daemon, and service configuration requirements continue to
apply; selecting this source revision does not configure or deploy a server.


Deployments that include the pagination extension also expose
``blockchain.name.get_value_proof_page`` at protocol 1.4.3 and later, but
only when ``server.features`` contains a valid
``namecoin_name_value_proof_page`` version 1 capability.  The protocol
version by itself does not advertise support.  The extension uses bounded
whole-entry pages, canonical stateless cursors and a pinned height/block
hash/transaction-count snapshot.  Chain extension is permitted; a reorg at
or below that snapshot requires a fresh operation.  Its transport-derived
page cap and operator configuration are described in the environment and
protocol documents.

The original ``blockchain.name.get_value_proof`` response and behavior are
unchanged, including its monolithic response, 100-entry limit and explicit
byte-limit errors.  Pagination is an availability improvement for long
histories, not a replacement proof type and not a reason to raise the
negotiated Electrum protocol maximum.

Trust model and proof limits
----------------------------

A returned proof authenticates transaction inclusion and name-update linkage
against an authenticated header-chain view.  It does not by itself prove the
latest value, nonexistence, complete current history, censorship resistance,
or selection of the valid chain with the most work.  A client must validate
the raw name operations, update ordering, expiration boundary, and every proof
against one authenticated chain view.

An SPV client therefore still trusts its selected ElectrumX server for
canonical-chain selection and complete current name history or nonexistence.
This is not verification equivalent to running a local Namecoin Core full
node.  Multiple servers returning the same proof format do not remove that
trust assumption.

The server rejects a selected proof chain that exceeds 100 updates or its
cumulative encoded-response byte budget.  It returns an explicit RPC error
instead of silently truncating the chain.  Clients must not interpret that
error as name absence or accept an incomplete prefix as authoritative.


Pagination does not change this trust boundary.  A sequence with
``complete=true`` means only that the server reached its selected
``history_end``, ``expired_gap`` or ``checkpoint`` terminal at the pinned
snapshot.  It does not establish latest value or active-state absence.  An
empty first ``history_end`` page is only server-purported absence, just like
the legacy empty result.  An ``expired_gap`` terminal never waives client
verification of the oldest returned FIRSTUPDATE/checkpoint anchor.

Clients must keep pages within one operation and reject mixed snapshots,
cursor sequences or interfaces.  They must verify transaction inclusion and
Merkle positions, including same-block ordering, before relying on
transaction order.  Work limits, invalid snapshots, oversized entries,
backend errors, timeouts and cancellation make the proof unavailable; none
may be converted into absence or a successful partial final page.  Stopping
before a verified terminal likewise provides no oldest-anchor or absence
claim.

Consensus state proofs are a separate experimental NMC1 integration
-------------------------------------------------------------------

Deployments whose Core daemon implements ``getnamestateproof`` may also
advertise ``namecoin_name_state_proof`` and serve
``blockchain.name.get_state_proof``.  This method uses Core's authenticated
active-name map at H and its delayed coinbase commitment at H+1.  It does not
use or change either history proof above.  The server preserves the raw
coinbase, Merkle branch and radix proof, supplies no root field, and checks
both hashes and the parent linkage against its indexed chain after the daemon
call and again before returning.

This is not an ElectrumX indexer-root scheme and cannot be emulated with a
longer history.  It requires the matching NMC1 Core consensus, proof RPC and
activation rules.  The current bridge work uses explicit regtest activation;
it neither enables nor claims mainnet NMC1.  Unsupported, preactivation,
pruned/unavailable, reorg, backend and resource-limit errors are explicit
availability failures, not absence.  Clients must still authenticate headers,
coinbase, Merkle position zero, the exact NMC1 commitment output and the radix
path, and must not relabel Active(H) as the state after H+1.  See the protocol
document for the exact envelope, limits and application error codes.

Reproducibility scope
---------------------

The full commit ID identifies the exact reviewed source.  It does not pin
Python dependencies, the Namecoin Core version, host-specific service
configuration, or a byte-reproducible binary.  Operators must review and
record those deployment inputs separately.
