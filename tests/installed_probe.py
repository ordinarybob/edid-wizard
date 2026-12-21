"""Executed explicitly in a scratch directory against the installed release wheel."""

import importlib.metadata
import json
import re
from pathlib import Path

import edid_wizard
from edid_wizard.web.app import create_app


def test_installed_app_and_asset_references():
    package = Path(edid_wizard.__file__).resolve().parent
    assert package.parent == (Path.cwd() / "installed").resolve()
    assert importlib.metadata.version("edid-wizard") == edid_wizard.__version__
    app = create_app()
    app.config["SERVER_NAME"] = f"127.0.0.1:{app.config['EDID_WIZARD_PORT']}"
    with app.test_client() as client:
        login = client.get("/")
        assert login.status_code == 200 and b"/static/login.js" in login.data
        nonce = client.get("/api/csrf-token").get_json()["csrf_token"]
        sign_in = client.post(
            "/api/login", json={"token": app.config["EDID_WIZARD_AUTH_TOKEN"]}, headers={"X-CSRF-Token": nonce}
        )
        assert sign_in.status_code == 200
        headers = {"X-CSRF-Token": sign_in.get_json()["csrf_token"]}
        index = client.get("/")
        assert index.status_code == 200 and b'id="wizard-dialog"' in index.data
        referenced = set(re.findall(r'(?:src|href)="(/static/[^"]+)"', (index.data + login.data).decode()))
        assert {"/static/app.js", "/static/wizards.js", "/static/login.css", "/static/style.css"} <= referenced
        assets = package / "web" / "static"
        paths = {"/static/" + p.relative_to(assets).as_posix(): p for p in assets.rglob("*") if p.is_file()}
        assert referenced <= set(paths)
        for url, path in paths.items():
            response = client.get(url)
            assert response.status_code == 200 and response.data == path.read_bytes(), url
        assert client.get("/favicon.ico").data == (package / "data" / "icon.svg").read_bytes()
        original = Path("display.bin").read_bytes().hex()
        source = client.post("/api/parse", json={"edid_hex": original}, headers=headers)
        assert source.status_code == 200
        response = client.post(
            "/api/modify",
            json={
                "original_hex": original,
                "edid_hex": original,
                "origin": source.get_json()["origin"],
                "modifications": [{"type": "cap_refresh", "params": {"max_hz": 100}}],
            },
            headers=headers,
        )
        assert response.status_code == 200
        result = response.get_json()
        assert result["review"]["valid_export"] and len(result["document"]["modes"]) == 41
        exported = client.post(
            "/api/export",
            json={
                "edid_hex": result["edid_hex"],
                "original_hex": original,
                "origin": result["origin"],
                "review_token": result["review_token"],
                "format": "bin",
            },
            headers=headers,
        )
        assert exported.status_code == 200 and exported.data.hex() == result["edid_hex"] != original


def test_example_plans_and_conversions(capsys):
    from edid_wizard.cli import main

    source = Path("display.bin")
    original = source.read_bytes()

    def call(*args):
        assert main([*args, "--json"]) == 0
        return json.loads(capsys.readouterr().out)

    catalog = call("catalog")
    assert {
        "set_cta_type7",
        "set_cta_type8",
        "set_cta_type10",
        "move_cta_timing",
        "remove_cta_timing",
        "set_display_color_management",
        "set_displayid_adaptive_sync",
        "set_displayid_interface",
        "set_displayid_range",
        "set_displayid_formula",
        "set_displayid_compact_timing",
        "move_displayid_descriptor",
        "remove_displayid_descriptor",
    } <= set(catalog["operations"])
    for name, count in (("limit-refresh", 41), ("limit-vrr", 45), ("add-timing", 49)):
        output = name + ".bin"
        args = ("modify", str(source), "--plan", "examples/" + name + ".json", "-o", output)
        preview = call(*args, "--dry-run")
        assert not preview["written"] and not Path(output).exists()
        saved = call(*args, "--confirm")
        assert saved["written"] and saved["changed"] and saved["sha256"] == preview["sha256"]
        assert call("validate", output, "--original", str(source))["ok"]
        assert len(call("inspect", output)["modes"]) == count
        diff = call("diff", str(source), output)
        assert not diff["identical"] and diff["total_byte_changes"] > 0
        assert source.read_bytes() == original
    assert call("modify", str(source), "--output-format", "dat", "-o", "sample.dat", "--confirm")["written"]
    assert call("modify", "sample.dat", "--input-format", "dat", "-o", "roundtrip.bin", "--confirm")["written"]
    assert Path("roundtrip.bin").read_bytes() == original


def test_cli_verifies_reference_bytes_and_installation_id(monkeypatch, capsys):
    from edid_wizard import persist, system
    from edid_wizard.cli import main

    port = "card1-HDMI-A-1"
    identifier = "1" * 32
    raw = Path("display.bin").read_bytes()
    status = {
        "issues": [],
        "installation_id": identifier,
        "effective_hex": raw.hex(),
        "persisted_hex": raw.hex(),
        "apply_verified": True,
    }
    monkeypatch.setattr(system, "read_edid_from_drm", lambda name: raw)
    monkeypatch.setattr(persist, "get_persistence_status", lambda name: status)
    assert main(["read", port, "-o", "original.bin", "--confirm"]) == 0
    assert main(["restore", "original.bin", "-o", "recovered.bin", "--confirm"]) == 0
    assert Path("recovered.bin").read_bytes() == raw
    capsys.readouterr()
    verify = ["verify", port, "original.bin", "--json", "--installation-id"]
    assert main([*verify, identifier]) == 0
    assert json.loads(capsys.readouterr().out)["ok"]
    assert main([*verify, "2" * 32]) != 0
    status["effective_hex"] = raw[:-1].hex()
    assert main([*verify, identifier]) != 0
