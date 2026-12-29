"""Loopback launch authentication, session rotation and request isolation."""

from __future__ import annotations

import pytest

pytest.importorskip("flask")

from edid_wizard.web import listener_config  # noqa: E402
from edid_wizard.web.app import create_app  # noqa: E402
from tests.browser_workspace import browser  # noqa: E402, F401
from tests.web_helpers import authenticated_client, local_client  # noqa: E402


@pytest.fixture
def app():
    return create_app()


def _login(client, token):
    nonce = client.get("/api/csrf-token").json["csrf_token"]
    return client.post("/api/login", json={"token": token}, headers={"X-CSRF-Token": nonce})


def test_launch_page_is_private_and_query_never_unlocks(app):
    client = local_client(app)
    token = app.config["EDID_WIZARD_AUTH_TOKEN"]
    page = client.get("/")
    assert page.status_code == 200 and b"/static/login.js" in page.data
    assert token.encode() not in page.data and b"/static/app.js" not in page.data
    assert client.get("/static/login.js").status_code == 200
    assert client.get("/api/catalog").status_code == 401
    response = client.get("/", query_string={"token": token})
    assert response.status_code == 400 and token.encode() not in response.data
    assert client.get("/api/catalog").status_code == 401
    assert _login(client, "wrong").status_code == 401
    assert _login(client, token).status_code == 200
    assert b"/static/login.js" not in client.get("/").data
    assert client.get("/api/catalog").status_code == 200


def test_csrf_rotation_and_signed_cookie_replay(app):
    client = local_client(app)
    token = app.config["EDID_WIZARD_AUTH_TOKEN"]
    assert client.post("/api/login", json={"token": token}).status_code == 403
    nonce = client.get("/api/csrf-token").json["csrf_token"]
    response = client.post("/api/login", json={"token": token}, headers={"X-CSRF-Token": nonce})
    assert response.json["csrf_token"] != nonce and token.encode() not in response.data
    cookie = response.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    assert client.post("/api/modify", json={}, headers={"X-CSRF-Token": nonce}).status_code == 403
    other = create_app()
    assert other.secret_key != app.secret_key and other.config["EDID_WIZARD_AUTH_TOKEN"] != token
    assert other.config["SESSION_COOKIE_NAME"] == app.config["SESSION_COOKIE_NAME"]
    restarted = local_client(other)
    key = app.config["SESSION_COOKIE_NAME"]
    restarted.set_cookie(key, client.get_cookie(key, domain="127.0.0.1").value, domain="127.0.0.1")
    assert restarted.get("/api/catalog").status_code == 401


@pytest.mark.parametrize("testing", [False, True])
def test_no_disable_auth_paths(monkeypatch, testing):
    monkeypatch.setenv("EDID_WIZARD_NO_AUTH", "1")
    monkeypatch.setenv("EDID_WIZARD_SECRET", "known-value")
    monkeypatch.setenv("EDID_WIZARD_EXTRA_HOSTS", "example.test")
    app = create_app()
    app.testing = testing
    assert app.secret_key != "known-value"
    client = local_client(app)
    assert client.get("/api/connectors").status_code == 401
    assert client.get("/", headers={"Host": "example.test"}).status_code == 403
    app.config["EDID_WIZARD_AUTH_TOKEN"] = None
    assert _login(client, "").status_code == 401
    assert client.get("/api/catalog").status_code == 401


@pytest.mark.parametrize("host", ["example.test", "localhost:5001", "127.0.0.1:1", "127.0.0.1.test:5000"])
def test_strict_host_and_remote_address(app, host):
    client = authenticated_client(app)
    assert client.get("/api/catalog", headers={"Host": host}).status_code == 403
    assert client.get("/api/catalog", environ_overrides={"REMOTE_ADDR": "192.0.2.1"}).status_code == 403
    assert client.get("/api/catalog", headers={"Origin": "http://localhost:9000"}).status_code == 403


def test_null_origin_rejected_and_same_origin_post_allowed(app):
    from pathlib import Path

    client = authenticated_client(app)
    resp = client.post("/api/connectors", headers={"Origin": "null"})
    # POST /api/connectors is 405 normally, so before_request must reject with 403 first.
    assert resp.status_code == 403
    data = resp.get_json()
    assert data["code"] == "host_not_allowed"
    assert "local page origin" in data["error"]
    assert "printed at startup" not in data["error"]

    allowed = client.post("/api/diff", json={}, headers={"Origin": "http://127.0.0.1:5000"})
    assert allowed.status_code != 403

    static_dir = Path(__file__).resolve().parent.parent / "edid_wizard" / "web" / "static"
    for name in ("app.js", "signal.js", "login.js"):
        source = (static_dir / name).read_text(encoding="utf-8")
        assert 'referrerPolicy: "no-referrer"' not in source, f"{name} must not use no-referrer"
        assert "referrerPolicy: 'no-referrer'" not in source, f"{name} must not use no-referrer"


def test_custom_bound_port_and_ipv6(app):
    default_cookie = app.config["SESSION_COOKIE_NAME"]
    app.config.update(listener_config(49876))
    assert app.config["SESSION_COOKIE_NAME"] != default_cookie
    client = authenticated_client(app)
    assert client.get("/api/catalog").status_code == 200
    assert client.get("/", headers={"Host": "localhost:5000"}).status_code == 403
    # Use the real IPv6 origin instead of overriding Host on an IPv4-bound test client.
    app.config["SERVER_NAME"] = None
    ipv6 = app.test_client()
    ipv6.environ_base["REMOTE_ADDR"] = "::1"
    url = "http://[::1]:49876"
    page = ipv6.get("/", base_url=url)
    assert page.status_code == 200 and b"/static/login.js" in page.data
    assert ipv6.get("/api/catalog", base_url=url).status_code == 401
    nonce = ipv6.get("/api/csrf-token", base_url=url).json["csrf_token"]
    login = ipv6.post("/api/login", base_url=url, json={"token": app.config["EDID_WIZARD_AUTH_TOKEN"]},
                      headers={"Origin": url, "X-CSRF-Token": nonce})
    assert login.status_code == 200
    assert ipv6.get("/api/catalog", base_url=url).status_code == 200
    assert ipv6.get("/api/catalog", base_url=url, headers={"Origin": "http://127.0.0.1:49876"}).status_code == 403


@pytest.mark.parametrize("host", ["localhost", "[::1]"])
def test_signed_cookie_is_bound_to_literal_loopback_origin(app, host):
    original = authenticated_client(app)
    key = app.config["SESSION_COOKIE_NAME"]
    cookie = original.get_cookie(key, domain="127.0.0.1")
    app.config["SERVER_NAME"] = None
    client = app.test_client(use_cookies=False)
    headers = {"Cookie": f"{key}={cookie.value}"}
    assert client.get("/api/catalog", base_url="http://127.0.0.1:5000", headers=headers).status_code == 200
    assert client.get("/api/catalog", base_url=f"http://{host}:5000", headers=headers).status_code == 401


def test_invalid_requests_do_not_log_private_data(app, capsys, monkeypatch):
    client = authenticated_client(app)
    secret = "private-example-value"

    def fail():
        raise RuntimeError(secret)

    monkeypatch.setattr("edid_wizard.web.app.list_drm_connectors", fail)
    response = client.get("/api/connectors")
    assert response.status_code == 500 and secret.encode() not in response.data
    assert response.json["request_id"] == response.headers["X-Request-ID"]
    assert client.post("/api/_trace", json={"token": secret}).status_code == 404
    assert secret not in capsys.readouterr().err
    assert "no-store" in response.headers["Cache-Control"]


@pytest.mark.e2e
def test_two_launch_ports_keep_trial_history_in_one_browser_profile(browser, monkeypatch):  # noqa: F811
    # Use one Chromium cookie jar and two real login handshakes. Every tab
    # request goes to a Flask test client with no independent cookie jar.
    clients = {}

    def route_trial(route):
        client = clients.get(route.request.url)
        if client is None:
            route.abort()
            return
        jar = context.cookies(route.request.url)
        cookies = "; ".join(f"{item['name']}={item['value']}" for item in jar)
        response = client.get("/api/trials", headers={"Cookie": cookies})
        route.fulfill(status=response.status_code, json=response.get_json())

    def open_editor(context, port):
        editor = create_app()
        editor.config.update(listener_config(port))
        login = authenticated_client(editor)
        with login.session_transaction() as session:
            original = session["owner"]
        history = [{"trial_id": f"trial-{port}"}]
        monkeypatch.setattr(editor.extensions["edid_wizard_trials"], "recent",
                            lambda owner: history if owner == original else [])
        name = editor.config["SESSION_COOKIE_NAME"]
        signed = login.get_cookie(name, domain="127.0.0.1")
        origin = f"http://127.0.0.1:{port}"
        context.add_cookies([{
            "url": origin + "/", "name": name, "value": signed.value, "httpOnly": True, "sameSite": "Strict",
        }])
        address = origin + "/api/trials"
        clients[address] = editor.test_client(use_cookies=False)
        tab = context.new_page()
        assert tab.goto(address).json() == {"trials": history}
        return tab, history

    context = browser.new_context(service_workers="block")
    try:
        context.route("**/*", route_trial)
        first, second = open_editor(context, 5000), open_editor(context, 49876)
        for tab, history in (first, second):
            assert tab.reload().json() == {"trials": history}
    finally:
        context.close()
