# -*- coding: utf-8 -*-
"""styxx.pq — every status verify() documents, produced from envelopes built here, and the files."""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import os

import pytest

from styxx import clock, pq, slhdsa

FAST = "SLH-DSA-SHA2-128f"
DATA = b"nothing crosses unseen\n"


@pytest.fixture(scope="module")
def key():
    secret, public = pq.new_key(FAST)
    sk = bytes.fromhex(secret["sk"])
    return {"secret": secret, "public": public, "sk": sk, "pk": bytes.fromhex(public["pk"]), "kid": public["key_id"]}


@pytest.fixture(scope="module")
def env(key):
    return pq.sign_bytes(DATA, "UPDATE.md", FAST, key["sk"], key["pk"], key["kid"])


def test_key_id_is_the_digest_of_the_canonical_alg_and_pk(key):
    assert key["kid"] == pq.key_id(FAST, key["pk"])
    assert pq.key_id(FAST, key["pk"]) != pq.key_id("SLH-DSA-SHA2-128s", key["pk"])
    assert len(key["kid"]) == 64


def test_an_honest_envelope_is_held(env, key):
    r = pq.verify_bytes(DATA, env, expect_key_id=key["kid"])
    assert r["status"] == "HELD"
    assert all(r["checks"].values())
    assert r["envelope_digest"] == pq.envelope_digest(env)
    assert env["statement"]["subject"] == {"name": "UPDATE.md", "sha256": hashlib.sha256(DATA).hexdigest(),
                                           "size": len(DATA)}


def test_other_bytes_are_subject_mismatch(env):
    assert pq.verify_bytes(DATA + b"x", env)["status"] == "SUBJECT_MISMATCH"
    assert pq.verify_bytes(b"", env)["status"] == "SUBJECT_MISMATCH"


def test_the_subject_name_is_signed(env):
    e = copy.deepcopy(env)
    e["statement"]["subject"]["name"] = "OTHER.md"
    r = pq.verify_bytes(DATA, e)
    assert r["status"] == "SIGNATURE_INVALID"
    assert r["checks"]["subject"] is True


def test_a_flipped_signature_bit_is_signature_invalid(env):
    e = copy.deepcopy(env)
    raw = bytearray(base64.b64decode(e["signature"]))
    raw[100] ^= 1
    e["signature"] = base64.b64encode(bytes(raw)).decode()
    assert pq.verify_bytes(DATA, e)["status"] == "SIGNATURE_INVALID"


def test_a_swapped_key_is_key_id_mismatch(env):
    _, other = pq.new_key(FAST)
    e = copy.deepcopy(env)
    e["pk"] = other["pk"]
    assert pq.verify_bytes(DATA, e)["status"] == "KEY_ID_MISMATCH"


def test_a_resigned_envelope_under_another_key_is_key_not_expected(key):
    secret, public = pq.new_key(FAST)
    sk = bytes.fromhex(secret["sk"])
    forged = pq.sign_bytes(DATA, "UPDATE.md", FAST, sk, bytes.fromhex(public["pk"]), public["key_id"])
    assert pq.verify_bytes(DATA, forged)["status"] == "HELD"            # held under its own key, which names no one
    r = pq.verify_bytes(DATA, forged, expect_key_id=key["kid"])
    assert r["status"] == "KEY_NOT_EXPECTED"


def test_an_unknown_parameter_set_is_unknown_alg(env):
    e = copy.deepcopy(env)
    e["statement"]["alg"] = "SLH-DSA-SHAKE-128s"
    assert pq.verify_bytes(DATA, e)["status"] == "UNKNOWN_ALG"


@pytest.mark.parametrize("mutate", [
    lambda e: e.update(extra=1),
    lambda e: e.pop("pk"),
    lambda e: e.update(spec="styxx/pq/sig/0.2"),
    lambda e: e["statement"].update(spec="other"),
    lambda e: e["statement"]["subject"].update(size=True),
    lambda e: e["statement"]["subject"].update(size=-1),
    lambda e: e["statement"]["subject"].update(sha256=e["statement"]["subject"]["sha256"].upper()),
    lambda e: e["statement"].update(key_id=e["statement"]["key_id"][:-1]),
    lambda e: e.update(pk=e["pk"].upper()),
    lambda e: e.update(signature=e["signature"][:-1]),
    lambda e: e.update(signature=" " + e["signature"]),
    lambda e: e.update(signature=base64.b64encode(base64.b64decode(e["signature"])[:-16]).decode()),
    lambda e: e.update(pk=e["pk"][:-2]),
], ids=["extra-key", "missing-pk", "spec", "statement-spec", "bool-size", "negative-size", "upper-sha",
        "short-key-id", "upper-pk", "truncated-b64", "space-b64", "short-signature", "short-pk"])
def test_malformed_envelopes_are_named_and_never_raise(env, mutate):
    e = copy.deepcopy(env)
    mutate(e)
    r = pq.verify_bytes(DATA, e)
    assert r["status"] == "MALFORMED_ENVELOPE", r
    assert r["detail"]


@pytest.mark.parametrize("thing", [None, [], "x", 3, {"spec": pq.SIG_SPEC}])
def test_non_envelopes_are_malformed(thing):
    assert pq.verify_bytes(DATA, thing)["status"] == "MALFORMED_ENVELOPE"


def test_files_round_trip_and_keys_are_never_overwritten(tmp_path):
    prefix = str(tmp_path / "lab")
    secret_path, public_path, public = pq.keygen_files(prefix, FAST)
    if os.name == "posix":
        assert (os.stat(secret_path).st_mode & 0o777) == 0o600
    assert pq.load_public(str(public_path)) == public
    assert pq.load_secret(str(secret_path))[3] == public["key_id"]
    with pytest.raises(pq.PqError):
        pq.keygen_files(prefix, FAST)

    subject = tmp_path / "UPDATE.md"
    subject.write_bytes(DATA)
    out_path, env = pq.sign_file(str(subject), str(secret_path))
    assert out_path.read_bytes() == pq.envelope_bytes(env)
    assert out_path.read_bytes().endswith(b"}\n")
    assert pq.verify_file(str(subject), expect_key_id=public["key_id"])["status"] == "HELD"
    subject.write_bytes(DATA + b"edited")
    assert pq.verify_file(str(subject))["status"] == "SUBJECT_MISMATCH"


def test_an_envelope_file_with_a_key_written_twice_is_malformed(tmp_path, env):
    text = pq.envelope_bytes(env).decode()
    dup = text.replace('{"pk":', '{"pk":"00","pk":', 1)
    p = tmp_path / "x.pqsig.json"
    p.write_text(dup, encoding="utf-8")
    (tmp_path / "x").write_bytes(DATA)
    r = pq.verify_file(str(tmp_path / "x"), str(p))
    assert r["status"] == "MALFORMED_ENVELOPE" and "twice" in r["detail"]


def test_a_secret_file_whose_key_id_is_not_its_own_is_refused(tmp_path, key):
    rec = dict(key["secret"], key_id="0" * 64)
    p = tmp_path / "bad.pqsecret.json"
    p.write_text(json.dumps(rec), encoding="utf-8")
    with pytest.raises(pq.PqError):
        pq.load_secret(str(p))


def test_anchor_kinds_and_digests(tmp_path, key, env):
    pub = tmp_path / "lab.pqkey.json"
    pub.write_bytes(json.dumps(key["public"]).encode())
    sig = tmp_path / "UPDATE.md.pqsig.json"
    sig.write_bytes(pq.envelope_bytes(env))
    assert pq.anchor_for(str(pub)) == ("pq-key", key["kid"])
    assert pq.anchor_for(str(sig)) == ("pq-sig", pq.envelope_digest(env))
    assert clock.memo("pq-key", key["kid"]) == f"styxx pq-key {key['kid']}"
    other = tmp_path / "other.json"
    other.write_text('{"spec": "something else"}', encoding="utf-8")
    with pytest.raises(pq.PqError):
        pq.anchor_for(str(other))


def test_the_default_parameter_set_is_128s_and_holds():
    secret, public = pq.new_key()
    assert public["alg"] == "SLH-DSA-SHA2-128s" == slhdsa.DEFAULT
    e = pq.sign_bytes(b"x", "x", public["alg"], bytes.fromhex(secret["sk"]), bytes.fromhex(public["pk"]), public["key_id"])
    assert len(base64.b64decode(e["signature"])) == 7856
    assert pq.verify_bytes(b"x", e, expect_key_id=public["key_id"])["status"] == "HELD"
    # 7856 bytes end in one '=': the character before it carries two pad bits. Setting one decodes to the
    # same bytes, and is still refused, because only the canonical encoding is read.
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    s = e["signature"]
    assert s.endswith("=") and not s.endswith("==")
    loose = s[:-2] + alphabet[alphabet.index(s[-2]) | 1] + "="
    assert loose != s and base64.b64decode(loose) == base64.b64decode(s)
    assert pq.verify_bytes(b"x", dict(e, signature=loose))["status"] == "MALFORMED_ENVELOPE"


def test_the_styxx_command_hands_every_argument_to_pq(tmp_path, capsys, monkeypatch):
    from styxx import cli
    monkeypatch.chdir(tmp_path)
    assert cli.main(["pq", "keygen", "lab", "--params", FAST]) == 0
    assert "key_id:" in capsys.readouterr().out
    with pytest.raises(SystemExit) as exc:
        cli.main(["pq", "--help"])
    assert exc.value.code == 0
    assert "keygen" in capsys.readouterr().out


def test_cli_keygen_sign_verify_anchor(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert pq.main(["keygen", "lab", "--params", FAST]) == 0
    out = capsys.readouterr().out
    assert "styxx pq-key " in out and clock.CURRENT_MINT in out and clock.CURRENT_CREATOR in out
    (tmp_path / "UPDATE.md").write_bytes(DATA)
    assert pq.main(["sign", "UPDATE.md", "--key", "lab.pqsecret.json"]) == 0
    assert "styxx pq-sig " in capsys.readouterr().out
    assert pq.main(["verify", "UPDATE.md", "--key", "lab.pqkey.json"]) == 0
    assert capsys.readouterr().out.startswith("HELD")
    assert pq.main(["verify", "UPDATE.md", "--key-id", "f" * 64]) == 1
    assert "KEY_NOT_EXPECTED" in capsys.readouterr().out
    assert pq.main(["anchor", "UPDATE.md.pqsig.json"]) == 0
    assert pq.main(["verify", "MISSING.md"]) == 2
    assert pq.main(["keygen", "lab", "--params", FAST]) == 2
