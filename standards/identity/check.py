"""Check the PNP code space, all built-in IEEE prefixes, and two CID transports."""
from __future__ import annotations

import csv
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) != 2 or not __debug__:
    raise SystemExit("Run python3 -I -B check.py SOURCE_DIR without optimization")
SOURCE = Path(sys.argv[1]).resolve()
if not (SOURCE / "edid_wizard/_pnp_id_codec.py").is_file():
    raise SystemExit("The specified source directory does not contain EDID Wizard")
sys.path.insert(0, str(SOURCE))
from edid_wizard._pnp_id_codec import decode_pnp_id, encode_pnp_id
from edid_wizard.diagnostics import observations
from edid_wizard.modifier.displayid import _manufacturer as encode_vendor
from edid_wizard.parser import parse_edid
from edid_wizard.parser._common import OUI_HDMI, OUI_HF_VSDB
from edid_wizard.parser._cta_aux import DOLBY_AUDIO_PREFIX, HDR10_PREFIX, parse_product_information
from edid_wizard.parser.base import base_declaration_issues
from edid_wizard.parser.cta import OUI_AMD, OUI_DOLBY
from edid_wizard.validation import validate_candidate, validate_export


def checksum(data):
    return bytes(data).ljust(127, b"\0") + bytes([-sum(data) & 255])


def base(pnp, extensions=0):
    b = bytearray(127)
    b[:10] = bytes.fromhex("00 ff ff ff ff ff ff 00") + pnp
    b[16:21] = bytes((1, 36, 1, 4, 0x80))
    b[24] = 2
    b[35] = 0x20
    b[38:54] = b"\x01\x01" * 8
    b[54:72] = bytes.fromhex("d6 09 80 a0 20 e0 2d 10 10 60 a2 00 00 00 00 00 00 18")
    b[72:90] = bytes.fromhex("00 00 00 fc 00") + b"Original\n    "
    b[90:126] = bytes.fromhex("00 00 00 10").ljust(18, b"\0") * 2
    b[126] = extensions
    return checksum(b)


def pnp():
    # Direct Cartesian product. The encoder and decoder cannot mask a shared byte-order bug.
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    expected = {}
    for i, a in enumerate(alphabet, 1):
        for j, b in enumerate(alphabet, 1):
            for k, c in enumerate(alphabet, 1):
                word = ((i * 32 + j) * 32 + k).to_bytes(2, "big")
                name = a + b + c
                expected[word] = name
                assert encode_pnp_id(name) == word and decode_pnp_id(word) == name, name
    assert len(expected) == 17576
    # Retain malformed firmware for inspection. Catch it at the write boundary.
    for n in range(65536):
        word = n.to_bytes(2, "big")
        edid = parse_edid(base(word))
        invalid = any("manufacturer ID" in issue for issue in base_declaration_issues(edid))
        assert invalid == (word not in expected), word.hex()
    samples = json.loads((HERE / "registries.json").read_bytes())
    assert samples["pnp"]["sentinel"]
    for raw in samples["pnp"]["exceptional"]:
        try:
            encode_pnp_id(raw)
        except ValueError:
            continue
        raise AssertionError(f"Uncorrected registry value was encoded: {raw!r}")


def locales():
    """Validate country and language fields independently in their 30-bit envelope."""
    from edid_wizard.parser.localized import parse_localized_block

    def rows(name, digest):
        data = (HERE / name).read_bytes()
        assert hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest() == digest, name
        return list(csv.DictReader(data.decode("utf8").splitlines()))

    languages = rows("languages.csv", "741e97075e5551bea3ba35a0dd56fd51bf0918222c0b9b52a02d2b4ce6266951")
    countries = rows("countries.csv", "45f94031ab93c66f9d35e6ef2b981a5ef27f124bc6fa86711020ab08f26cbe94")
    pairs = rows("aliases.csv", "4d6ae566e93acb5bf3878c134cc5ecabfebf66fb0da84d43f647366f5403b717")
    assert len(languages) == 506 and len(countries) == 249 and len(pairs) == 20
    names = {r["alpha3"] for r in languages}
    assert all(set(pair.values()) <= names for pair in pairs)

    def read(language="", country=0):
        raw = (country << 15) | (int.from_bytes(encode_pnp_id(language), "big") if language else 0)
        table = b"\x0a\0" + raw.to_bytes(4, "big") + b"\1A\0\0"
        doc = parse_localized_block(checksum(bytes.fromhex("50 01 00 32 01") + table))
        assert (doc.tables[0].language, doc.tables[0].country) == (language, country)
        return doc.parse_warnings

    for row in languages:
        assert encode_pnp_id(row["alpha3"]).hex() == row["wire"]
        assert not read(row["alpha3"], 833)
    for row in countries:
        assert not read("ENG", int(row["numeric3"]))
    assert not read() and not read("QAA") and not read("QTZ")
    assert len(read("ZZZ", 999)) == 2


def vendors():
    snapshot = json.loads((HERE / "registries.json").read_bytes())
    examples = snapshot["oui"]["wire_examples"]
    wire = {"000C03": OUI_HDMI, "C45DD8": OUI_HF_VSDB, "00001A": OUI_AMD,
            "00D046": OUI_DOLBY, "90848B": HDR10_PREFIX[1:]}
    assert examples.keys() == wire.keys()
    assert DOLBY_AUDIO_PREFIX == b"\x11" + OUI_DOLBY
    assert HDR10_PREFIX[0] == 1
    for key, little in wire.items():
        big = bytes.fromhex(key)
        assert big[::-1] == little
        label = big.hex("-").upper()
        assert encode_vendor(label, True) == big
        assert parse_product_information(little).identifier == label


def transports():
    cid = bytes.fromhex("0d24")
    b = base(cid, 1)
    # Independent DisplayID 2.0 product ID with the IEEE bytes in display order.
    body = bytes.fromhex("20 00 0c 12 34 56 01 00 01 00 00 00 01 1a 00")
    body = body.ljust(121, b"\0")
    header = bytes([0x20, 0x79, 2, 0])
    section = checksum(b"\x70" + header + body + bytes([-sum(header + body) & 255]))
    did = parse_edid(b + section)
    assert did.displayid.product_identity.manufacturer == "12-34-56"
    # The same IEEE bytes in CTA travel least significant first.
    compact = bytes.fromhex("41 01 e4 21 56 34 12")
    wire = bytes.fromhex("41 01 e8 21 56 34 12 00 41 42 43")
    old = b + checksum(bytes([2, 3, len(compact) + 4, 0]) + compact)
    cta = b + checksum(bytes([2, 3, len(wire) + 4, 0]) + wire)
    new = parse_edid(cta)
    assert new.product_information.identifier == did.displayid.product_identity.manufacturer
    assert new.display_name == "ABC" and new.base.monitor_name == "Original"
    assert parse_edid(old).display_name == "Original"
    validate_export(base(cid), b + section)
    validate_export(old, cta)
    validate_candidate(old, cta)
    # JetKVM d5afd0ac2a15, video.go:21. The PIDB length includes its
    # version, even when no product name follows. Two byte orders can
    # produce the same checksum. Never reverse a target ID automatically.
    for first in range(256):
        payload = bytes.fromhex("02 03 0c 00 41 01 e5 21 30 52") + bytes([first, 0])
        sample = parse_edid(b + checksum(payload))
        assert sample.product_information.identifier == f"{first:02X}-52-30"
        assert sample.display_name == "Original"
        assert any("group bit" in s for s in observations(sample)) == bool(first & 1)
        assert any("without a name" in s for s in observations(sample))
    supplied = b + checksum(bytes.fromhex("02 03 0c 00 41 01 e5 21 30 52 53 00"))
    reversed_id = b + checksum(bytes.fromhex("02 03 0c 00 41 01 e5 21 53 52 30 00"))
    assert supplied[-1] == reversed_id[-1]
    assert parse_edid(reversed_id).product_information.identifier == "30-52-53"
    try:
        validate_candidate(supplied, reversed_id)
    except ValueError as error:
        assert "CTA product identifier differs" in str(error)
    else:
        raise AssertionError("Byte reversal replaced the target CID")

    # UEFI ADV and the IEEE MA-L example 00-00-1A. Use actual assignments
    # to test preservation, without deriving a general rule from the names.
    adv = bytes.fromhex("04 96")
    assert decode_pnp_id(adv) == "ADV"
    fixed = base(adv, 1)
    amd = fixed + checksum(bytes.fromhex("02 03 0b 00 41 01 e4 21 1a 00 00"))
    named = fixed + checksum(bytes.fromhex("02 03 0f 00 41 01 e8 21 1a 00 00 00 41 42 43"))
    replaced = fixed + checksum(bytes.fromhex("02 03 0b 00 41 01 e4 21 03 0c 00"))
    assert parse_edid(amd).product_information.identifier == "00-00-1A"
    assert parse_edid(replaced).product_information.identifier == "00-0C-03"
    validate_candidate(amd, named)
    try:
        validate_candidate(amd, replaced)
    except ValueError as error:
        assert "CTA product identifier differs" in str(error)
    else:
        raise AssertionError("A replacement OUI was accepted under the unchanged PNP ID")

    missing = b + checksum(bytes.fromhex("02 03 06 00 41 01"))
    for fn in (validate_candidate, validate_export):
        try:
            fn(cta, missing)
        except ValueError as error:
            assert "CID" in str(error)
        else:
            raise AssertionError("CID lost its only authority")


if __name__ == "__main__":
    pnp()
    vendors()
    locales()
    transports()
    print(
        "Identity: 65,536 PNP words, 17,576 legal encodings, five vendor IDs, "
        "two CID transports, 506 languages and 249 numeric codes agree."
    )
