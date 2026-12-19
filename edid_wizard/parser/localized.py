"""VESA LS-EXT Release A §§3–4. Table and string lengths count bytes."""

from __future__ import annotations

import codecs
from collections.abc import Iterator

from .._pnp_id_codec import decode_pnp_id
from ._common import BLOCK_SIZE, validate_checksum
from .models import EdidData, LocalizedBlock, LocalizedTable

ENCODINGS = ("UTF-8", "UTF-16BE", "UTF-32BE")
_MARKS = {
    "UTF-8": ((codecs.BOM_UTF8, "UTF-8"),),
    "UTF-16BE": ((codecs.BOM_UTF16_BE, "UTF-16BE"), (codecs.BOM_UTF16_LE, "UTF-16LE")),
    "UTF-32BE": ((codecs.BOM_UTF32_BE, "UTF-32BE"), (codecs.BOM_UTF32_LE, "UTF-32LE")),
}


# LS-EXT A references ISO 639-2 and numeric country codes. The public
# snapshots in standards/identity include both language code forms. Use
# them only for diagnostics since assignments change and may be local.
_LANGUAGES = frozenset((
    "AAR", "ABK", "ACE", "ACH", "ADA", "ADY", "AFA", "AFH", "AFR", "AIN", "AKA", "AKK", "ALB", "ALE", "ALG", "ALT",
    "AMH", "ANG", "ANP", "APA", "ARA", "ARC", "ARG", "ARM", "ARN", "ARP", "ART", "ARW", "ASM", "AST", "ATH", "AUS",
    "AVA", "AVE", "AWA", "AYM", "AZE", "BAD", "BAI", "BAK", "BAL", "BAM", "BAN", "BAQ", "BAS", "BAT", "BEJ", "BEL",
    "BEM", "BEN", "BER", "BHO", "BIH", "BIK", "BIN", "BIS", "BLA", "BNT", "BOD", "BOS", "BRA", "BRE", "BTK", "BUA",
    "BUG", "BUL", "BUR", "BYN", "CAD", "CAI", "CAR", "CAT", "CAU", "CEB", "CEL", "CES", "CHA", "CHB", "CHE", "CHG",
    "CHI", "CHK", "CHM", "CHN", "CHO", "CHP", "CHR", "CHU", "CHV", "CHY", "CMC", "CNR", "COP", "COR", "COS", "CPE",
    "CPF", "CPP", "CRE", "CRH", "CRP", "CSB", "CUS", "CYM", "CZE", "DAK", "DAN", "DAR", "DAY", "DEL", "DEN", "DEU",
    "DGR", "DIN", "DIV", "DOI", "DRA", "DSB", "DUA", "DUM", "DUT", "DYU", "DZO", "EFI", "EGY", "EKA", "ELL", "ELX",
    "ENG", "ENM", "EPO", "EST", "EUS", "EWE", "EWO", "FAN", "FAO", "FAS", "FAT", "FIJ", "FIL", "FIN", "FIU", "FON",
    "FRA", "FRE", "FRM", "FRO", "FRR", "FRS", "FRY", "FUL", "FUR", "GAA", "GAY", "GBA", "GEM", "GEO", "GER", "GEZ",
    "GIL", "GLA", "GLE", "GLG", "GLV", "GMH", "GOH", "GON", "GOR", "GOT", "GRB", "GRC", "GRE", "GRN", "GSW", "GUJ",
    "GWI", "HAI", "HAT", "HAU", "HAW", "HEB", "HER", "HIL", "HIM", "HIN", "HIT", "HMN", "HMO", "HRV", "HSB", "HUN",
    "HUP", "HYE", "IBA", "IBO", "ICE", "IDO", "III", "IJO", "IKU", "ILE", "ILO", "INA", "INC", "IND", "INE", "INH",
    "IPK", "IRA", "IRO", "ISL", "ITA", "JAV", "JBO", "JPN", "JPR", "JRB", "KAA", "KAB", "KAC", "KAL", "KAM", "KAN",
    "KAR", "KAS", "KAT", "KAU", "KAW", "KAZ", "KBD", "KHA", "KHI", "KHM", "KHO", "KIK", "KIN", "KIR", "KMB", "KOK",
    "KOM", "KON", "KOR", "KOS", "KPE", "KRC", "KRL", "KRO", "KRU", "KUA", "KUM", "KUR", "KUT", "LAD", "LAH", "LAM",
    "LAO", "LAT", "LAV", "LEZ", "LIM", "LIN", "LIT", "LOL", "LOZ", "LTZ", "LUA", "LUB", "LUG", "LUI", "LUN", "LUO",
    "LUS", "MAC", "MAD", "MAG", "MAH", "MAI", "MAK", "MAL", "MAN", "MAO", "MAP", "MAR", "MAS", "MAY", "MDF", "MDR",
    "MEN", "MGA", "MIC", "MIN", "MIS", "MKD", "MKH", "MLG", "MLT", "MNC", "MNI", "MNO", "MOH", "MON", "MOS", "MRI",
    "MSA", "MUL", "MUN", "MUS", "MWL", "MWR", "MYA", "MYN", "MYV", "NAH", "NAI", "NAP", "NAU", "NAV", "NBL", "NDE",
    "NDO", "NDS", "NEP", "NEW", "NIA", "NIC", "NIU", "NLD", "NNO", "NOB", "NOG", "NON", "NOR", "NQO", "NSO", "NUB",
    "NWC", "NYA", "NYM", "NYN", "NYO", "NZI", "OCI", "OJI", "ORI", "ORM", "OSA", "OSS", "OTA", "OTO", "PAA", "PAG",
    "PAL", "PAM", "PAN", "PAP", "PAU", "PEO", "PER", "PHI", "PHN", "PLI", "POL", "PON", "POR", "PRA", "PRO", "PUS",
    "QUE", "RAJ", "RAP", "RAR", "ROA", "ROH", "ROM", "RON", "RUM", "RUN", "RUP", "RUS", "SAD", "SAG", "SAH", "SAI",
    "SAL", "SAM", "SAN", "SAS", "SAT", "SCN", "SCO", "SEL", "SEM", "SGA", "SGN", "SHN", "SID", "SIN", "SIO", "SIT",
    "SLA", "SLK", "SLO", "SLV", "SMA", "SME", "SMI", "SMJ", "SMN", "SMO", "SMS", "SNA", "SND", "SNK", "SOG", "SOM",
    "SON", "SOT", "SPA", "SQI", "SRD", "SRN", "SRP", "SRR", "SSA", "SSW", "SUK", "SUN", "SUS", "SUX", "SWA", "SWE",
    "SYC", "SYR", "TAH", "TAI", "TAM", "TAT", "TEL", "TEM", "TER", "TET", "TGK", "TGL", "THA", "TIB", "TIG", "TIR",
    "TIV", "TKL", "TLH", "TLI", "TMH", "TOG", "TON", "TPI", "TSI", "TSN", "TSO", "TUK", "TUM", "TUP", "TUR", "TUT",
    "TVL", "TWI", "TYV", "UDM", "UGA", "UIG", "UKR", "UMB", "UND", "URD", "UZB", "VAI", "VEN", "VIE", "VOL", "VOT",
    "WAK", "WAL", "WAR", "WAS", "WEL", "WEN", "WLN", "WOL", "XAL", "XHO", "YAO", "YAP", "YID", "YOR", "YPK", "ZAP",
    "ZBL", "ZEN", "ZGH", "ZHA", "ZHO", "ZND", "ZUL", "ZUN", "ZXX", "ZZA",
))
_COUNTRIES = frozenset((
    "004", "008", "010", "012", "016", "020", "024", "028", "031", "032", "036", "040", "044", "048", "050", "051",
    "052", "056", "060", "064", "068", "070", "072", "074", "076", "084", "086", "090", "092", "096", "100", "104",
    "108", "112", "116", "120", "124", "132", "136", "140", "144", "148", "152", "156", "158", "162", "166", "170",
    "174", "175", "178", "180", "184", "188", "191", "192", "196", "203", "204", "208", "212", "214", "218", "222",
    "226", "231", "232", "233", "234", "238", "239", "242", "246", "248", "250", "254", "258", "260", "262", "266",
    "268", "270", "275", "276", "288", "292", "296", "300", "304", "308", "312", "316", "320", "324", "328", "332",
    "334", "336", "340", "344", "348", "352", "356", "360", "364", "368", "372", "376", "380", "384", "388", "392",
    "398", "400", "404", "408", "410", "414", "417", "418", "422", "426", "428", "430", "434", "438", "440", "442",
    "446", "450", "454", "458", "462", "466", "470", "474", "478", "480", "484", "492", "496", "498", "499", "500",
    "504", "508", "512", "516", "520", "524", "528", "531", "533", "534", "535", "540", "548", "554", "558", "562",
    "566", "570", "574", "578", "580", "581", "583", "584", "585", "586", "591", "598", "600", "604", "608", "612",
    "616", "620", "624", "626", "630", "634", "638", "642", "643", "646", "652", "654", "659", "660", "662", "663",
    "666", "670", "674", "678", "682", "686", "688", "690", "694", "702", "703", "704", "705", "706", "710", "716",
    "724", "728", "729", "732", "740", "744", "748", "752", "756", "760", "762", "764", "768", "772", "776", "780",
    "784", "788", "792", "795", "796", "798", "800", "804", "807", "818", "826", "831", "832", "833", "834", "840",
    "850", "854", "858", "860", "862", "876", "882", "887", "894",
))


def _locale_observations(table: LocalizedTable) -> Iterator[str]:
    lang = table.language
    if lang and lang not in _LANGUAGES and not "QAA" <= lang <= "QTZ":
        yield f"language {lang} is absent from the ISO 639-2 reference list"
    if table.country > 999:
        yield f"country code {table.country} exceeds three digits"
    elif table.country and f"{table.country:03d}" not in _COUNTRIES:
        yield f"country code {table.country:03d} is absent from the numeric country reference list"


def string_codec(encoding: str, data: bytes) -> tuple[bytes, str]:
    """A byte order mark applies to one field, never to its neighbors."""
    for mark, codec in _MARKS[encoding]:
        if data.startswith(mark):
            return mark, codec
    return b"", encoding


def string_fields(table: bytes) -> Iterator[bytes]:
    """Read only within an already bounded table, excluding its six header bytes."""
    pos = 6
    for name in ("manufacturer", "model", "serial"):
        if pos >= len(table) or pos + 1 + table[pos] > len(table):
            raise ValueError(f"Truncated {name} string")
        end = pos + 1 + table[pos]
        yield table[pos + 1:end]
        pos = end
    if pos != len(table):
        raise ValueError("Table size does not match the three string lengths")


def _table(data: bytes, offset: int) -> LocalizedTable:
    if data[1] & 0xF8:
        raise ValueError("Reserved table header bits are set")
    if data[1] >= len(ENCODINGS):
        raise ValueError(f"Reserved encoding {data[1]}")
    encoding = ENCODINGS[data[1]]
    locale = int.from_bytes(data[2:6], "big")
    if locale >> 30:
        raise ValueError("Reserved language ID bits are set")
    language = decode_pnp_id(data[4:6]) if locale & 0x7FFF else ""
    if any(not "A" <= letter <= "Z" for letter in language):
        raise ValueError("Invalid compressed language ID")
    strings = []
    for field in string_fields(data):
        mark, codec = string_codec(encoding, field)
        try:
            strings.append(field[len(mark):].decode(codec))
        except UnicodeDecodeError as exc:
            raise ValueError(f"Invalid {codec} in string {len(strings) + 1}") from exc
    return LocalizedTable(offset, len(data), encoding, language, locale >> 15, *strings)


def parse_localized_block(raw: bytes) -> LocalizedBlock:
    """Decode one intact LS-EXT. Never consume padding, a neighbor or the checksum."""
    if len(raw) != BLOCK_SIZE or raw[0] != 0x50:
        raise ValueError("Expected a 128-byte LS-EXT block")
    if not validate_checksum(raw):
        raise ValueError("LS-EXT checksum invalid")
    tables = []
    warnings = []
    # §§3.3–3.4 require backward-compatible readers regardless of the revision.
    if raw[1:3] != b"\x01\x00":
        warnings.append(f"Reading LS-EXT {raw[1]}.{raw[2]} with the 1.0 table format")
    pos = 5
    while pos < 127 and raw[pos]:
        end = pos + raw[pos]
        if raw[pos] < 9 or end > 127:
            raise ValueError(f"Invalid LS-EXT table size {raw[pos]} at byte {pos}")
        try:
            table = _table(raw[pos:end], pos)
        except ValueError as exc:
            raise ValueError(f"LS-EXT table at byte {pos}: {exc}") from exc
        warnings.extend(f"LS-EXT table at byte {pos}: {issue}" for issue in _locale_observations(table))
        tables.append(table)
        pos = end
    if any(raw[pos:127]):
        raise ValueError(f"Nonzero LS-EXT padding after byte {pos}")
    if not tables:
        raise ValueError("LS-EXT has no string tables")
    unicode_version = f"{raw[3] >> 4}.{raw[3] & 15}.{raw[4]}"
    return LocalizedBlock(bytes(raw), raw[1], raw[2], unicode_version, tuple(tables), tuple(warnings))


def localized_issues(document: EdidData) -> Iterator[str]:
    """Locale priority and uniqueness apply across all physical LS-EXT blocks."""
    seen: set[tuple[str, int]] = set()
    any_text = False
    for ext in document.extensions:
        if not isinstance(ext.decoded, LocalizedBlock):
            continue
        for table in ext.decoded.tables:
            key = (table.language, table.country)
            where = f"LS-EXT {ext.index} at byte {table.offset}"
            if key in seen:
                yield f"{where}: duplicate locale {table.language or 'unspecified'}/{table.country:03d}"
            elif key == ("", 0) and seen:
                yield f"{where}: the neutral table must be first in the first LS-EXT block"
            seen.add(key)
            any_text |= bool(table.manufacturer or table.model or table.serial)
    if seen:
        if document.base.edid_revision < 3:
            yield "LS-EXT requires EDID 1.3 or newer"
        if not any_text:
            yield "LS-EXT requires at least one nonempty string"


def validate_localized(document: EdidData) -> None:
    """Check the inspected document before committing an edit or delivering bytes."""
    for ext in document.extensions:
        if ext.tag == 0x50 and (ext.error or not isinstance(ext.decoded, LocalizedBlock)):
            raise ValueError(f"Extension {ext.index}: {ext.error or 'Unreadable LS-EXT'}")
    issue = next(localized_issues(document), None)
    if issue:
        raise ValueError(issue)
