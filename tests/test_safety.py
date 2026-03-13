"""Tests for safety invariant documentation (PRINCIPLES.md)."""

import os


class TestPrinciples:
    def test_principles_exists(self):
        principles_path = os.path.join(os.path.dirname(__file__), "..", "PRINCIPLES.md")
        assert os.path.isfile(principles_path), "PRINCIPLES.md must exist"

    def test_principles_has_six_sections(self):
        principles_path = os.path.join(os.path.dirname(__file__), "..", "PRINCIPLES.md")
        with open(principles_path) as f:
            content = f.read()
        for keyword in [
            "Display Protection",
            "Structural Integrity",
            "Write Safety",
            "Recovery",
            "Bandwidth Validation",
            "Defense in Depth",
        ]:
            assert keyword in content, f"PRINCIPLES.md must mention '{keyword}'"
