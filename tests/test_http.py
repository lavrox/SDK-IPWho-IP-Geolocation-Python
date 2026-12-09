"""Requests against a local stand-in server that replays recorded API responses.

No API key and no network access are needed.
"""

import json
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

import pytest
import requests

from ipwho import APIResponseError, Browser, InvalidIPError, IPWhoClient, IpGeoResponse, RateLimitError

KEY = "sk.test_secret_value"


def fixture(name):
    return (Path(__file__).parent / "fixtures" / f"{name}.json").read_text("utf-8")


class Stub:
    def __init__(self):
        self.requests = []
        self.reply(200, fixture("lookup"))

    def reply(self, status, body):
        self.status, self.body = status, body


@pytest.fixture
def stub():
    state = Stub()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            state.requests.append((self.path, dict(self.headers)))
            self.send_response(state.status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(state.body.encode("utf-8"))

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{server.server_address[1]}"
    yield state
    server.shutdown()
    server.server_close()


@pytest.fixture
def client(stub, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    return IPWhoClient(KEY, base_url=stub.url)


def test_key_is_in_the_header_and_never_in_the_url(stub, client):
    client.lookup("8.8.8.8")
    client.me()
    stub.reply(200, fixture("bulk"))
    client.bulk(["8.8.8.8", "1.1.1.1"])
    assert len(stub.requests) == 3
    for path, headers in stub.requests:
        assert headers["Authorization"] == f"Bearer {KEY}"
        assert KEY not in path
        assert "apikey" not in path.lower()


def test_netrc_cannot_replace_the_key(stub, client, tmp_path, monkeypatch):
    netrc = tmp_path / "netrc"
    netrc.write_text("default login someone password else\n")
    netrc.chmod(0o600)
    monkeypatch.setenv("NETRC", str(netrc))
    client.lookup("8.8.8.8")
    assert stub.requests[0][1]["Authorization"] == f"Bearer {KEY}"


def test_lookup_maps_the_response(stub, client):
    data = client.lookup("8.8.8.8").data
    assert stub.requests[0][0] == "/ip/8.8.8.8"
    assert data.ip == "8.8.8.8"
    assert data.geo_location.country == "United States"
    assert data.geo_location.country_code == "US"
    assert data.geo_location.dial_code == "+1"
    assert data.connection.asn_number == 15169
    assert data.timezone.time_zone == "America/Chicago"
    assert data.currency.code == "USD"


def test_lookup_accepts_a_null_currency(stub, client):
    stub.reply(200, fixture("lookup-null-currency"))
    data = client.lookup("1.1.1.1").data
    assert data.ip == "1.1.1.1"
    assert data.currency is None
    assert data.connection.asn_number == 13335


@pytest.mark.parametrize("browser", ["unexpected", ["unexpected"], False], ids=["string", "list", "boolean"])
def test_lookup_rejects_non_object_browser_data(stub, client, browser):
    stub.reply(200, json.dumps({"success": True, "data": {"userAgent": {"browser": browser}}}))
    with pytest.raises(APIResponseError, match=r"userAgent\.browser must be an object or null") as caught:
        client.lookup("192.0.2.1")
    assert KEY not in str(caught.value)
    assert caught.value.__context__ is None


def test_lookup_ignores_unknown_browser_properties_without_exposing_the_key(stub, client):
    browser = {"name": "Offline browser", KEY: "ignored"}
    stub.reply(200, json.dumps({"success": True, "data": {"userAgent": {"browser": browser}}}))
    result = client.lookup("192.0.2.1").data.user_agent.browser
    assert result == Browser(name="Offline browser")
    assert KEY not in repr(result)


@pytest.mark.parametrize("agent", [{}, {"browser": None}], ids=["omitted", "null"])
def test_lookup_preserves_default_browser_for_optional_component(stub, client, agent):
    stub.reply(200, json.dumps({"success": True, "data": {"userAgent": agent}}))
    assert client.lookup("192.0.2.1").data.user_agent.browser == Browser()


def test_bulk_returns_the_data_for_every_address(stub, client):
    stub.reply(200, fixture("bulk"))
    rows = client.bulk(["8.8.8.8", "1.1.1.1", "192.168.0.1", "9.9.9.9"]).data.response_array
    assert len(rows) == 4

    assert rows[0].success and rows[0].data.ip == "8.8.8.8"
    assert rows[0].data.geo_location.country == "United States"
    assert rows[0].data.connection.asn_number == 15169

    assert rows[1].success and rows[1].data.ip == "1.1.1.1"
    assert rows[1].data.currency is None
    assert rows[1].data.connection.asn_number == 13335

    assert not rows[2].success
    assert rows[2].data.ip == "192.168.0.1"
    assert rows[2].data.geo_location is None
    assert rows[2].message == "Reserved range/Invalid IP address"

    assert not rows[3].success
    assert rows[3].data.ip == "9.9.9.9"
    assert "quota" in rows[3].message


def test_bulk_preserves_mixed_flat_and_nested_rows(stub, client):
    ipv6, ipv4 = "2001:db8::1", "192.0.2.1"
    nested = {"success": True, "data": {"ip": ipv6, "geoLocation": {"country": "US"}}}
    stub.reply(200, json.dumps({"success": True, "data": {"responseArray": [
        nested,
        {"success": False, "ip": ipv4, "message": "No location"},
        {"success": True, "ip": ipv6, "currency": None},
        {"success": False, "data": None, "message": "Unavailable"},
    ]}}))

    rows = client.bulk([ipv6, ipv4, ipv6, ipv4]).data.response_array
    assert [row.data.ip if row.data else None for row in rows] == [ipv6, ipv4, ipv6, None]
    assert [row.success for row in rows] == [True, False, True, False]
    assert rows[0].data.geo_location.country == "US"
    assert rows[1].message == "No location"
    assert rows[2].data.currency is None
    assert rows[3].message == "Unavailable"


@pytest.mark.parametrize("row", [
    pytest.param({"success": True, "data": KEY}, id="string"),
    pytest.param({"success": True, "data": []}, id="list"),
    pytest.param({"success": False, "data": []}, id="failed-row-list"),
    pytest.param({"success": True, "data": None}, id="null"),
    pytest.param({"success": True}, id="omitted"),
])
def test_bulk_rejects_malformed_nested_row_data(stub, client, row):
    stub.reply(200, json.dumps({"success": True, "data": {"responseArray": [row]}}))
    with pytest.raises(APIResponseError, match="nested bulk row data must be an object") as caught:
        client.bulk(["192.0.2.1"])
    assert KEY not in str(caught.value)


@pytest.mark.parametrize("payload", [
    pytest.param({"success": True}, id="omitted-data"),
    pytest.param({"success": True, "data": {"ip": KEY}}, id="omitted-array"),
    pytest.param({"success": True, "data": {"responseArray": None}}, id="null-array"),
])
def test_bulk_requires_the_success_response_array(stub, client, payload):
    stub.reply(200, json.dumps(payload))
    with pytest.raises(APIResponseError, match=r"bulk data\.responseArray is required") as caught:
        client.bulk(["192.0.2.1"])
    assert KEY not in str(caught.value)
    sdk_frames = traceback.TracebackException.from_exception(caught.value, capture_locals=True).stack[1:]
    assert all(KEY not in repr(frame.locals) for frame in sdk_frames)


def test_fields_and_format_are_the_only_query_parameters(stub, client):
    client.lookup("8.8.8.8", fields="geoLocation,timezone")
    assert stub.requests[0][0] == "/ip/8.8.8.8?get=geoLocation%2Ctimezone"
    stub.reply(200, "ip,8.8.8.8")
    assert client.lookup("8.8.8.8", format="csv").data.ip == "ip,8.8.8.8"
    assert stub.requests[1][0] == "/ip/8.8.8.8?format=csv"


@pytest.mark.parametrize(
    "status, body, error",
    [
        (404, '{"success":false,"message":"Reserved range/Invalid IP address"}', InvalidIPError),
        (429, '{"error":"rate_limit_exceeded"}', RateLimitError),
        (401, '{"error":"invalid_api_key"}', APIResponseError),
    ],
)
def test_http_errors(stub, client, status, body, error):
    stub.reply(status, body)
    with pytest.raises(error) as caught:
        client.lookup("8.8.8.8")
    assert KEY not in str(caught.value)


def test_connection_failure_does_not_reveal_the_key():
    unreachable = IPWhoClient(KEY, base_url="http://127.0.0.1:1")
    with pytest.raises(APIResponseError) as caught:
        unreachable.lookup("8.8.8.8")
    assert KEY not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


@pytest.mark.parametrize(
    "status, body, error_type, detail",
    [
        (404, f"Not found for {KEY}", InvalidIPError, "Not found for [redacted]"),
        (429, json.dumps({"message": f"Quota exceeded for {KEY}"}), RateLimitError, "Quota exceeded for [redacted]"),
        (401, json.dumps({"error": f"Rejected {KEY}"}), APIResponseError, "HTTP 401: Rejected [redacted]"),
        (200, json.dumps({"success": False, "message": f"Invalid {KEY}"}), APIResponseError, "Invalid [redacted]"),
        (200, f"Invalid JSON mentioning {KEY}", APIResponseError, "Invalid JSON response"),
    ],
)
def test_server_errors_expose_only_sanitized_diagnostics(stub, client, caplog, status, body, error_type, detail):
    caplog.set_level("DEBUG", logger="urllib3")
    stub.reply(status, body)
    with pytest.raises(error_type) as caught:
        client.lookup("8.8.8.8")
    error = caught.value
    assert str(error) == detail
    assert error.__cause__ is None
    assert error.__context__ is None
    assert not hasattr(error, "request")
    assert not hasattr(error, "response")
    assert KEY not in "".join(traceback.format_exception(type(error), error, error.__traceback__))
    assert KEY not in caplog.text


def test_transport_error_drops_the_authenticated_request(client, stub, monkeypatch):
    def fail(request, **kwargs):
        assert request.headers["Authorization"] == f"Bearer {KEY}"
        raise requests.ConnectionError(f"Connection stopped for {KEY}", request=request)

    monkeypatch.setattr(client._session.get_adapter(stub.url), "send", fail)
    with pytest.raises(APIResponseError) as caught:
        client.lookup("8.8.8.8")
    error = caught.value
    assert str(error) == "Request failed: Connection stopped for [redacted]"
    assert error.__cause__ is None
    assert error.__context__ is None
    assert not hasattr(error, "request")
    assert not hasattr(error, "response")
    assert KEY not in "".join(traceback.format_exception(type(error), error, error.__traceback__))


def test_bulk_error_message_redacts_a_url_encoded_key(stub, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    key = "sk.review+placeholder"
    client = IPWhoClient(key, base_url=stub.url)
    stub.reply(200, json.dumps({"success": True, "data": {"responseArray": [
        {"success": False, "ip": "192.0.2.1", "message": f"Rejected {quote(key, safe='')}"},
    ]}}))
    row = client.bulk(["192.0.2.1"]).data.response_array[0]
    assert row.data.ip == "192.0.2.1"
    assert row.message == "Rejected [redacted]"


@pytest.mark.parametrize(
    "status, payload, detail",
    [
        (200, [], "expected an object"),
        (200, {"success": True, "data": None}, "data must be an object"),
        (200, {"success": True, "data": {"responseArray": [None]}}, "bulk row must be an object"),
        (200, {"success": True, "data": {"currency": []}}, "currency must be an object or null"),
        (200, {"success": True, "data": {"responseArray": {}}}, "responseArray must be an array or null"),
        (200, {"success": True, "message": {"detail": KEY}}, "message must be a string or null"),
        (502, [], "HTTP 502"),
    ],
)
def test_malformed_payloads_raise_sdk_errors(stub, client, status, payload, detail):
    stub.reply(status, json.dumps(payload))
    with pytest.raises(APIResponseError, match=detail) as caught:
        client.lookup("8.8.8.8")
    assert KEY not in str(caught.value)


def test_unrelated_parser_errors_are_not_reclassified(client, monkeypatch):
    def broken_parser(payload):
        raise TypeError("parser programming error")

    monkeypatch.setattr(IpGeoResponse, "from_dict", broken_parser)
    with pytest.raises(TypeError, match="parser programming error"):
        client.lookup("8.8.8.8")


def test_key_with_surrounding_whitespace_is_trimmed(stub, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    IPWhoClient(f"  {KEY}\n", base_url=stub.url).lookup("8.8.8.8")
    assert stub.requests[0][1]["Authorization"] == f"Bearer {KEY}"


def test_key_with_invalid_characters_is_rejected_without_repeating_it():
    with pytest.raises(ValueError) as caught:
        IPWhoClient("sk.secret_part\nmore")
    assert "secret_part" not in str(caught.value)
    with pytest.raises(ValueError, match="api_key is required"):
        IPWhoClient("  \n")
    with pytest.raises(ValueError, match="api_key is required"):
        IPWhoClient(123)
