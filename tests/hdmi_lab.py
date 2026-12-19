"""Minimal isolated CTA fixtures for testing variable-length HDMI fields."""

from edid_wizard.layout import cta_records, pack_cta
from edid_wizard.modifier._common import replace_extension
from edid_wizard.parser import EdidData


def room_for_latency(edid: EdidData) -> EdidData:
    """Remove the unrelated AMD record to free room for latency in the full LG CTA."""
    assert edid.cta and edid.cta_index
    raw = edid.cta.raw
    records = [r.wire for r in cta_records(raw) if not (r.tag == 3 and r.payload.startswith(b"\x1a\x00\x00"))]
    return replace_extension(edid, edid.cta_index, pack_cta(raw, records))
