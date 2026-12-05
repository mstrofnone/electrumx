# ElectrumX - python electrum server

```
Licence: MIT
Original Author: Neil Booth
Current Maintainers: The Electrum developers
Language: Python (>= 3.10)
```

[![Latest PyPI package](https://badge.fury.io/py/e_x.svg)](https://pypi.org/project/e-x/)
[![Build Status](https://github.com/spesmilo/electrumx/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/spesmilo/electrumx/actions/workflows/ci.yml)

This project is a fork of [kyuupichan/electrumx](https://github.com/kyuupichan/electrumx).
The original author dropped support for Bitcoin, which we intend to keep.

ElectrumX allows users to run their own Electrum server. It connects to your
full node and indexes the blockchain, allowing efficient querying of the history of
arbitrary addresses. The server can be exposed publicly, and joined to the public network
of servers via peer discovery. As of May 2020, a significant chunk of the public
Electrum server network runs ElectrumX.

### Documentation

See [readthedocs](https://electrumx-spesmilo.readthedocs.io).

### Namecoin SPV production source

For `mstrofnone/electrumx`, `master` is the supported public source line for
Namecoin name-value proof serving. It contains the reviewed production
implementation at commit
[`f823311dacc5d1bb682fa59c08ac81550a5d97c2`](https://github.com/mstrofnone/electrumx/commit/f823311dacc5d1bb682fa59c08ac81550a5d97c2).
The commit immediately following that revision adds documentation only.

See the [Namecoin SPV production source and trust-model guide](docs/namecoin-spv-production.rst)
for exact checkout instructions, historical branch distinctions, proof limits,
and the security properties this protocol does not provide. Name-value SPV
proofs do not replace the name-state validation of a Namecoin Core full node.

### Releases

ElectrumX is generally mature software and usually running git HEAD in production is fine.
Alternatively, conservative people can run from the latest tag, for which there are also releases on PyPI:
```
$ pip install e-x
```
