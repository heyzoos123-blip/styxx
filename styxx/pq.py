# -*- coding: utf-8 -*-
"""styxx.pq — post-quantum signatures over exact bytes, with the clock as their timestamp.

Spec: ``docs/protocols/pq-signatures-v0.1.md``. The signature is SLH-DSA (FIPS 205, ``styxx.slhdsa``),
whose only assumption is SHA-256. It signs a statement naming the sha256 and size of a file's exact
bytes, so any artifact the lab writes (a sworn receipt, an OATH certificate, a charon log, a build
update) can carry a signature that a quantum computer able to break ed25519 cannot forge.

    python -m styxx.pq keygen lab                          # lab.pqsecret.json (0600) and lab.pqkey.json
    python -m styxx.pq anchor lab.pqkey.json               # the clock memo binding the key: pq-key <key_id>
    python -m styxx.pq sign UPDATE.md --key lab.pqsecret.json      # writes UPDATE.md.pqsig.json
    python -m styxx.pq verify UPDATE.md --key lab.pqkey.json       # HELD, or the earliest check that failed
    python -m styxx.pq anchor UPDATE.md.pqsig.json         # the clock memo for the signature: pq-sig <digest>

What verify() checks, in this order; the earliest failure is the status, and ``checks`` records every
check that was computed:

    MALFORMED_ENVELOPE  not the object section 3 of the spec defines: a key missing, extra or written
                        twice, a value of the wrong type, hex that is not lowercase or not the right
                        length, base64 that is not canonical
    UNKNOWN_ALG         the statement names a parameter set styxx.slhdsa does not implement
    KEY_ID_MISMATCH     the statement's key_id is not the key_id of the envelope's pk
    KEY_NOT_EXPECTED    a key was given to verify against, and this is another key
    SUBJECT_MISMATCH    the bytes given are not the bytes the statement names (sha256 or size)
    SIGNATURE_INVALID   SLH-DSA does not verify the statement under pk
    HELD                everything above held

What HELD shows, and what it does not. HELD shows that whoever holds the secret key behind
``key_id`` signed a statement naming exactly these bytes. It does not show who that is: a key is a
person's only where something outside the envelope binds it, and the lab's binding is a ``pq-key``
anchor, a memo carrying the key_id on a $STYXX transfer signed by the creator wallet, made while
ed25519 still holds (``styxx.clock``). It does not show when: the envelope carries no time, and a
``pq-sig`` anchor bounds the envelope's existence by a block time. It does not show that anything
the bytes say is true. The statement's ``subject.name`` is the name the signer gave the file; it is
signed, and verify() never compares it with anything.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from . import slhdsa
from .attestation import jcs

KEY_SPEC = "styxx/pq/key/0.1"
SECRET_SPEC = "styxx/pq/secret/0.1"
SIG_SPEC = "styxx/pq/sig/0.1"
STATEMENT_SPEC = "styxx/pq/statement/0.1"
CONTEXT = b"styxx/pq/sig/0.1"      # the FIPS 205 context string of every signature this module makes
_HEX = frozenset("0123456789abcdef")

STATUSES = ("MALFORMED_ENVELOPE", "UNKNOWN_ALG", "KEY_ID_MISMATCH", "KEY_NOT_EXPECTED",
            "SUBJECT_MISMATCH", "SIGNATURE_INVALID", "HELD")


class PqError(ValueError):
    """A key file or an argument this module refuses; verification never raises it, it returns a status."""


def _is_hex(s: Any, nbytes: Optional[int] = None) -> bool:
    if not isinstance(s, str) or len(s) % 2 or any(c not in _HEX for c in s):
        return False
    return nbytes is None or len(s) == 2 * nbytes


def _b64(s: Any) -> Optional[bytes]:
    """Standard base64 with padding, canonical: the decoded bytes re-encode to the same string."""
    if not isinstance(s, str):
        return None
    try:
        raw = base64.b64decode(s, validate=True)
    except (binascii.Error, ValueError):
        return None
    return raw if base64.b64encode(raw).decode("ascii") == s else None


def _canonical(obj: dict) -> bytes:
    return jcs(obj).encode("utf-8")


def key_id(alg: str, pk: bytes) -> str:
    """sha256 of the canonical JSON {"alg": alg, "pk": hex(pk)}: one id per key and parameter set."""
    return hashlib.sha256(_canonical({"alg": alg, "pk": pk.hex()})).hexdigest()


def _loads_strict(raw: bytes) -> Any:
    """JSON with every object's keys written once; a key written twice is refused, never resolved."""
    def pairs(items):
        out = {}
        for k, v in items:
            if k in out:
                raise ValueError(f"key {k!r} written twice")
            out[k] = v
        return out
    return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)


# ------------------------------------------------------------------------------------------- keys

def new_key(params: str = slhdsa.DEFAULT) -> Tuple[dict, dict]:
    """A fresh key: (secret record, public record). Nothing is written."""
    sk, pk = slhdsa.keygen(params)
    kid = key_id(params, pk)
    return ({"spec": SECRET_SPEC, "alg": params, "sk": sk.hex(), "key_id": kid},
            {"spec": KEY_SPEC, "alg": params, "pk": pk.hex(), "key_id": kid})


def keygen_files(prefix: str, params: str = slhdsa.DEFAULT) -> Tuple[Path, Path, dict]:
    """Write PREFIX.pqsecret.json (created 0600, never overwritten) and PREFIX.pqkey.json."""
    secret_path, public_path = Path(prefix + ".pqsecret.json"), Path(prefix + ".pqkey.json")
    for p in (secret_path, public_path):
        if p.exists():
            raise PqError(f"{p} exists; a key file is never overwritten")
    secret, public = new_key(params)
    fd = os.open(str(secret_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(_canonical(secret) + b"\n")
    public_path.write_bytes(_canonical(public) + b"\n")
    return secret_path, public_path, public


def load_secret(path: str) -> Tuple[str, bytes, bytes, str]:
    """(alg, sk, pk, key_id) from a secret key file, refused unless its key_id is its own."""
    try:
        rec = _loads_strict(Path(path).read_bytes())
    except (OSError, ValueError, UnicodeDecodeError) as e:
        raise PqError(f"{path}: not a readable key file ({e})") from None
    if not isinstance(rec, dict) or rec.get("spec") != SECRET_SPEC or set(rec) != {"spec", "alg", "sk", "key_id"}:
        raise PqError(f"{path}: not a {SECRET_SPEC} record")
    p = slhdsa.PARAMS.get(rec["alg"])
    if p is None:
        raise PqError(f"{path}: unknown parameter set {rec['alg']!r}")
    if not _is_hex(rec["sk"], p.sk_bytes):
        raise PqError(f"{path}: sk is not {p.sk_bytes} bytes of lowercase hex")
    sk = bytes.fromhex(rec["sk"])
    pk = sk[2 * p.n:]
    if key_id(rec["alg"], pk) != rec["key_id"]:
        raise PqError(f"{path}: the recorded key_id is not this key's")
    return rec["alg"], sk, pk, rec["key_id"]


def load_public(path: str) -> dict:
    """A public key record, refused unless its key_id is its own."""
    try:
        rec = _loads_strict(Path(path).read_bytes())
    except (OSError, ValueError, UnicodeDecodeError) as e:
        raise PqError(f"{path}: not a readable key file ({e})") from None
    if not isinstance(rec, dict) or rec.get("spec") != KEY_SPEC or set(rec) != {"spec", "alg", "pk", "key_id"}:
        raise PqError(f"{path}: not a {KEY_SPEC} record")
    p = slhdsa.PARAMS.get(rec["alg"])
    if p is None or not _is_hex(rec["pk"], p.pk_bytes):
        raise PqError(f"{path}: not a public key of a supported parameter set")
    if key_id(rec["alg"], bytes.fromhex(rec["pk"])) != rec["key_id"]:
        raise PqError(f"{path}: the recorded key_id is not this key's")
    return rec


# ------------------------------------------------------------------------------------------- sign

def statement(alg: str, kid: str, data: bytes, name: str) -> dict:
    return {"spec": STATEMENT_SPEC, "alg": alg, "key_id": kid,
            "subject": {"name": name, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}}


def sign_bytes(data: bytes, name: str, alg: str, sk: bytes, pk: bytes, kid: str) -> dict:
    """The envelope over `data`: a statement naming its sha256 and size, signed under CONTEXT."""
    st = statement(alg, kid, data, name)
    sig = slhdsa.sign(_canonical(st), sk, ctx=CONTEXT, params=alg)
    return {"spec": SIG_SPEC, "statement": st, "pk": pk.hex(), "signature": base64.b64encode(sig).decode("ascii")}


def envelope_bytes(env: dict) -> bytes:
    """The bytes an envelope file holds: its canonical JSON and one LF."""
    return _canonical(env) + b"\n"


def envelope_digest(env: dict) -> str:
    """sha256 of the envelope's canonical JSON (without the LF): the digest a pq-sig anchor carries."""
    return hashlib.sha256(_canonical(env)).hexdigest()


def sign_file(subject: str, secret_path: str, out: Optional[str] = None, name: Optional[str] = None) -> Tuple[Path, dict]:
    alg, sk, pk, kid = load_secret(secret_path)
    data = Path(subject).read_bytes()
    env = sign_bytes(data, name if name is not None else Path(subject).name, alg, sk, pk, kid)
    out_path = Path(out) if out else Path(subject + ".pqsig.json")
    out_path.write_bytes(envelope_bytes(env))
    return out_path, env


# ----------------------------------------------------------------------------------------- verify

def _shape(env: Any) -> Optional[str]:
    """None if the envelope has the shape of section 3, else what is wrong with it."""
    if not isinstance(env, dict):
        return "the envelope is not an object"
    if set(env) != {"spec", "statement", "pk", "signature"}:
        return f"envelope keys are {sorted(env)}, not ['pk', 'signature', 'spec', 'statement']"
    if env["spec"] != SIG_SPEC:
        return f"spec is {env['spec']!r}, not {SIG_SPEC!r}"
    st = env["statement"]
    if not isinstance(st, dict) or set(st) != {"spec", "alg", "key_id", "subject"}:
        return "the statement's keys are not ['alg', 'key_id', 'spec', 'subject']"
    if st["spec"] != STATEMENT_SPEC:
        return f"statement spec is {st['spec']!r}, not {STATEMENT_SPEC!r}"
    if not isinstance(st["alg"], str):
        return "alg is not a string"
    if not _is_hex(st["key_id"], 32):
        return "key_id is not 64 lowercase hex digits"
    sub = st["subject"]
    if not isinstance(sub, dict) or set(sub) != {"name", "sha256", "size"}:
        return "the subject's keys are not ['name', 'sha256', 'size']"
    if not isinstance(sub["name"], str):
        return "subject.name is not a string"
    if not _is_hex(sub["sha256"], 32):
        return "subject.sha256 is not 64 lowercase hex digits"
    if isinstance(sub["size"], bool) or not isinstance(sub["size"], int) or not 0 <= sub["size"] <= 2 ** 53 - 1:
        return "subject.size is not an integer from 0 to 2^53-1"
    if not _is_hex(env["pk"]):
        return "pk is not lowercase hex"
    if _b64(env["signature"]) is None:
        return "signature is not canonical standard base64"
    return None


def verify_bytes(data: bytes, env: Any, expect_key_id: Optional[str] = None) -> Dict[str, Any]:
    """The verdict on `env` as a signature over `data`. Never raises on any envelope."""
    out: Dict[str, Any] = {"status": None, "checks": {}}
    c = out["checks"]

    def done(status: str, detail: Optional[str] = None) -> Dict[str, Any]:
        out["status"] = status
        if detail:
            out["detail"] = detail
        return out

    problem = _shape(env)
    c["shape"] = problem is None
    if problem:
        return done("MALFORMED_ENVELOPE", problem)
    st = env["statement"]
    out.update(alg=st["alg"], key_id=st["key_id"], subject=st["subject"])
    p = slhdsa.PARAMS.get(st["alg"])
    c["alg"] = p is not None
    if p is None:
        return done("UNKNOWN_ALG", f"{st['alg']!r} is not one of {sorted(slhdsa.PARAMS)}")
    pk = bytes.fromhex(env["pk"])
    sig = _b64(env["signature"])
    if len(pk) != p.pk_bytes or len(sig) != p.sig_bytes:  # type: ignore[arg-type]
        c["shape"] = False
        return done("MALFORMED_ENVELOPE", f"a {p.name} key is {p.pk_bytes} bytes and a signature {p.sig_bytes}; "
                                          f"these are {len(pk)} and {len(sig)}")  # type: ignore[arg-type]
    c["key_id"] = key_id(st["alg"], pk) == st["key_id"]
    if expect_key_id is not None:
        c["key_expected"] = st["key_id"] == expect_key_id
    c["subject"] = (hashlib.sha256(data).hexdigest() == st["subject"]["sha256"] and len(data) == st["subject"]["size"])
    c["signature"] = slhdsa.verify(_canonical(st), sig, pk, ctx=CONTEXT, params=st["alg"])  # type: ignore[arg-type]
    if not c["key_id"]:
        return done("KEY_ID_MISMATCH", "the statement's key_id is not the key_id of the envelope's pk")
    if expect_key_id is not None and not c["key_expected"]:
        return done("KEY_NOT_EXPECTED", f"signed by {st['key_id']}, not by {expect_key_id}")
    if not c["subject"]:
        return done("SUBJECT_MISMATCH", f"the bytes given are {len(data)} bytes with sha256 "
                                        f"{hashlib.sha256(data).hexdigest()}; the statement names "
                                        f"{st['subject']['size']} bytes with sha256 {st['subject']['sha256']}")
    if not c["signature"]:
        return done("SIGNATURE_INVALID")
    out["envelope_digest"] = envelope_digest(env)
    return done("HELD")


def read_envelope(path: str) -> Any:
    """The parsed envelope, or a string saying why the file is not JSON with each key written once."""
    try:
        return _loads_strict(Path(path).read_bytes())
    except (ValueError, UnicodeDecodeError) as e:
        return f"not JSON with each key written once: {e}"


def verify_file(subject: str, envelope: Optional[str] = None, expect_key_id: Optional[str] = None) -> Dict[str, Any]:
    env_path = envelope or subject + ".pqsig.json"
    env = read_envelope(env_path)
    if isinstance(env, str):
        return {"status": "MALFORMED_ENVELOPE", "checks": {"shape": False}, "detail": env}
    return verify_bytes(Path(subject).read_bytes(), env, expect_key_id)


# ----------------------------------------------------------------------------------------- anchor

def anchor_for(path: str) -> Tuple[str, str]:
    """(kind, digest) for a public key record (pq-key, its key_id) or an envelope (pq-sig, its digest)."""
    rec = read_envelope(path)
    if isinstance(rec, dict) and rec.get("spec") == KEY_SPEC:
        return "pq-key", load_public(path)["key_id"]
    if isinstance(rec, dict) and rec.get("spec") == SIG_SPEC:
        problem = _shape(rec)
        if problem:
            raise PqError(f"{path}: {problem}")
        return "pq-sig", envelope_digest(rec)
    raise PqError(f"{path}: neither a {KEY_SPEC} record nor a {SIG_SPEC} envelope")


# -------------------------------------------------------------------------------------------- cli

def _print_anchor(kind: str, digest: str) -> None:
    from . import clock
    print(f"memo:    {clock.memo(kind, digest)}")
    print(f"command: {clock.command(kind, digest)}")
    line = clock.record_line(kind, digest, "<the transaction signature>")
    print("record:  once it confirms, append to papers/charon/anchors.jsonl, with tx replaced and n set:")
    print("         " + json.dumps(line))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m styxx.pq", description="post-quantum signatures over exact bytes")
    sub = ap.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("keygen", help="write PREFIX.pqsecret.json (0600) and PREFIX.pqkey.json")
    k.add_argument("prefix")
    k.add_argument("--params", default=slhdsa.DEFAULT, choices=sorted(slhdsa.PARAMS))
    s = sub.add_parser("sign", help="sign a file's exact bytes; writes FILE.pqsig.json")
    s.add_argument("subject")
    s.add_argument("--key", required=True, help="the .pqsecret.json file")
    s.add_argument("--out", default=None)
    s.add_argument("--name", default=None, help="the subject name to sign (default: the file's name)")
    v = sub.add_parser("verify", help="HELD, or the earliest check that failed")
    v.add_argument("subject")
    v.add_argument("--sig", default=None, help="the envelope (default: SUBJECT.pqsig.json)")
    g = v.add_mutually_exclusive_group()
    g.add_argument("--key", default=None, help="a .pqkey.json the signature must be under")
    g.add_argument("--key-id", default=None, help="the key_id the signature must be under")
    v.add_argument("--json", action="store_true")
    a = sub.add_parser("anchor", help="the clock memo for a .pqkey.json (pq-key) or a .pqsig.json (pq-sig)")
    a.add_argument("file")
    args = ap.parse_args(argv)

    try:
        if args.cmd == "keygen":
            secret_path, public_path, public = keygen_files(args.prefix, args.params)
            print(f"wrote {secret_path} (mode 0600: keep it offline, never commit it) and {public_path}")
            print(f"key_id:  {public['key_id']}  ({public['alg']})")
            print("bind the key to the creator wallet before anything is signed with it:")
            _print_anchor("pq-key", public["key_id"])
            return 0
        if args.cmd == "sign":
            out_path, env = sign_file(args.subject, args.key, args.out, args.name)
            print(f"wrote {out_path}")
            print(f"subject: {env['statement']['subject']['sha256']}  ({env['statement']['subject']['size']} bytes)")
            print(f"key_id:  {env['statement']['key_id']}")
            print(f"digest:  {envelope_digest(env)}")
            _print_anchor("pq-sig", envelope_digest(env))
            return 0
        if args.cmd == "verify":
            expect = load_public(args.key)["key_id"] if args.key else args.key_id
            if expect is not None and not _is_hex(expect, 32):
                raise PqError("--key-id is 64 lowercase hex digits")
            r = verify_file(args.subject, args.sig, expect)
            if args.json:
                print(json.dumps(r, indent=1, sort_keys=True))
            else:
                line = f"{r['status']}  {args.subject}"
                if r.get("key_id"):
                    line += f"  key_id={r['key_id']}"
                if r.get("detail"):
                    line += f"  — {r['detail']}"
                if r["status"] == "HELD" and expect is None:
                    line += "  (no --key or --key-id given: held under the envelope's own key, which names no one)"
                print(line)
            return 0 if r["status"] == "HELD" else 1
        if args.cmd == "anchor":
            kind, digest = anchor_for(args.file)
            _print_anchor(kind, digest)
            return 0
    except (PqError, OSError) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    return 2  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
