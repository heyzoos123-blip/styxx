# styxx.pq v0.1: post-quantum signatures over exact bytes

Status: DRAFT, 2026-12-03. Implemented by `styxx/pq.py` and `styxx/slhdsa.py`; tested by
`tests/test_pq.py`, `tests/test_slhdsa.py` and the roster tests in `tests/test_clock.py`. Nothing outside
the lab implements, emits or checks these objects.

## 1. What problem this answers

Every signature and anchor the lab has rests on ed25519: the creator wallet that sends `styxx.clock`
anchors and the keys `styxx.handoff` signs with. A quantum computer that runs Shor's algorithm at that
size recovers an ed25519 secret key from its public key. After that day an ed25519 signature shows
nothing, and an anchor shows only what was anchored before it. This spec gives the lab a signature whose
only assumption is SHA-256, and uses the clock, while ed25519 still holds, to bind that signature's key
to the creator wallet.

## 2. The scheme

SLH-DSA, FIPS 205 (August 2024), the pure external interface (Algorithms 22 and 24), hedged signing
(fresh randomness per signature). Parameter sets: `SLH-DSA-SHA2-128s` by default (signature 7856 bytes)
and `SLH-DSA-SHA2-128f` (17088 bytes, faster to sign). Both are NIST security category 1, and every
function in them is SHA-256. The context string of every signature is the 16 bytes `styxx/pq/sig/0.1`.

SLH-DSA is stateless. A WOTS or XMSS key must never sign twice with one leaf, so whoever holds it has to
keep a counter, and two machines holding one key can reuse a leaf without knowing it. Nothing has to be
remembered between SLH-DSA signatures.

`styxx/slhdsa.py` was written from the standard. It reproduces NIST's ACVP vectors for both parameter
sets: the subset in `tests/fixtures/slhdsa_acvp_subset.json` runs on every commit, and when the module
was written it reproduced every SHA2-128s and SHA2-128f vector of the full ACVP files (keyGen 20,
sigVer 56, sigGen 56). The fixture names its source commit and the sha256 of each source file, and
`scripts/slhdsa_acvp_subset.py` rebuilds it.

## 3. Objects

Every object is JSON, and every digest is sha256 over the RFC 8785 canonical text of an object
(`styxx.attestation.jcs`). In every object a key is written once: a file in which a key is written twice
is refused.

**key_id** of a key = sha256 of the canonical text of `{"alg": ALG, "pk": PK_HEX}`, as 64 lowercase hex.
The same public key bytes under another parameter set have another key_id.

**Public key record** (`NAME.pqkey.json`, meant to be published):
`{"spec": "styxx/pq/key/0.1", "alg": ALG, "pk": PK_HEX, "key_id": KEY_ID}`.

**Secret key record** (`NAME.pqsecret.json`, created with mode 0600, never overwritten, ignored by
`.gitignore`): `{"spec": "styxx/pq/secret/0.1", "alg": ALG, "sk": SK_HEX, "key_id": KEY_ID}`, where SK is
FIPS 205's `SK.seed || SK.prf || PK.seed || PK.root`. It is read only if its key_id is the key_id of the
public key it contains.

**Statement**, the bytes that are signed (its canonical text):

    {"spec": "styxx/pq/statement/0.1", "alg": ALG, "key_id": KEY_ID,
     "subject": {"name": NAME, "sha256": SHA256_OF_THE_BYTES, "size": NUMBER_OF_BYTES}}

**Envelope** (`FILE.pqsig.json`; the file holds its canonical text and one LF):

    {"spec": "styxx/pq/sig/0.1", "statement": STATEMENT, "pk": PK_HEX, "signature": BASE64}

Hex is lowercase. BASE64 is standard base64 with padding, and only the canonical encoding of a byte
string is read: an encoding whose pad bits are not zero decodes to the same bytes and is refused.

**Envelope digest** = sha256 of the envelope's canonical text, without the LF.

## 4. Verification

`verify(bytes, envelope, expected key_id or none)` returns the earliest status in the table below that applies. Every check is
computed and recorded in `checks`, so a reader sees all of them:

| status | when |
|---|---|
| `MALFORMED_ENVELOPE` | the envelope is not the object of section 3: a key missing, extra or written twice, a wrong type, a size outside 0..2^53-1 or written as a boolean, non-lowercase or wrong-length hex, non-canonical base64, or a key or signature of the wrong length for the parameter set |
| `UNKNOWN_ALG` | the parameter set is not one of section 2 |
| `KEY_ID_MISMATCH` | the statement's key_id is not the key_id of the envelope's pk |
| `KEY_NOT_EXPECTED` | an expected key_id was given and the statement names another |
| `SUBJECT_MISMATCH` | the sha256 or the size of the bytes is not the statement's |
| `SIGNATURE_INVALID` | SLH-DSA does not verify the statement's canonical text under pk with the context string |
| `HELD` | none of the above |

`subject.name` is signed and is never compared with anything: a file can be renamed and its envelope
still holds.

## 5. What HELD does not show

- **Who.** An envelope carries its own public key, so anyone can make one that holds. HELD names a person
  only when the caller gives the key_id to expect, and the caller only has that key_id from somewhere
  else. The lab's place for it is a `pq-key` anchor (section 6). Without an expected key, the command line
  says that it held under the envelope's own key, which names no one.
- **When.** The envelope carries no time. A `pq-sig` anchor bounds its existence by a block time.
- **That the bytes are true.** A signature says that the key holder signed a statement naming these
  bytes. It does not say that anything in them is true.
- **Side channels.** `styxx.slhdsa` is not constant-time. Sign on a machine you control.

## 6. Anchors (`styxx.clock`)

Two kinds are added to the clock's vocabulary:

- `styxx pq-key KEY_ID`: binds a key to the creator wallet. It is made once per key, before the key signs
  anything the lab publishes, and while ed25519 still holds. That is the reason to make it now: after the
  day ed25519 falls, an anchor made after that day shows nothing, and one made before it still bounds the
  binding by its block time.
- `styxx pq-sig ENVELOPE_DIGEST`: bounds an envelope's existence by a block time.

The clock's roster (`styxx.clock.MINTS`) pairs each $STYXX mint with its one creator wallet. Anchors are
now made on `G1DnVsXND2tznAq8tZm9uszisMVdzroDQjFGTnJMpump` from wallet
`49oUGE67C6hG1PQTdsRHkfsEUHn4YwcTSitiuotdg9pG`, and their recorded lines name that mint. A line that
names no mint is read against the original mint and its wallet, as before. A line cannot name a wallet.

## 7. Commands

    styxx pq keygen lab                          # lab.pqsecret.json (0600), lab.pqkey.json; prints the pq-key anchor
    styxx pq sign FILE --key lab.pqsecret.json   # FILE.pqsig.json; prints the pq-sig anchor
    styxx pq verify FILE --key lab.pqkey.json    # exit 0 on HELD, 1 on any other status, 2 on a refusal
    styxx pq verify FILE --key-id KEY_ID
    styxx pq anchor lab.pqkey.json               # or FILE.pqsig.json: the memo, the command and the line
    python -m styxx.clock verify papers/charon/anchors.jsonl

`styxx pq` and `python -m styxx.pq` are the same program.

## 8. Not in v0.1

- HashSLH-DSA (the pre-hash variant) and the SHAKE, 192 and 256 parameter sets.
- Revoking or rotating a key. A key is replaced by anchoring a new `pq-key`. Nothing marks the old one as
  withdrawn.
- A signature inside a sworn receipt, a capsule, an OATH certificate or a charon line. A signature here
  names a file's bytes from outside the file. Rung L3 of RECEIPT v0 ("signed and verified") stays
  reserved, and nothing in this spec declares it.
