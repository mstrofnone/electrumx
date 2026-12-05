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

Reproducibility scope
---------------------

The full commit ID identifies the exact reviewed source.  It does not pin
Python dependencies, the Namecoin Core version, host-specific service
configuration, or a byte-reproducible binary.  Operators must review and
record those deployment inputs separately.
