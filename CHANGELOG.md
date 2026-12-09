# Changelog

## [2.0.1] (unreleased)

- Handle null response blocks such as `currency` without losing the remaining lookup data.
- Parse current flat bulk rows and previously supported nested rows, preserving order and per-IP results.
- Send API keys as Bearer headers and redact them from SDK error diagnostics. Custom gateways must accept Bearer authentication.
- Report malformed response shapes, including user-agent components and bulk result envelopes, through SDK exceptions while preserving the existing HTTP error types.
- Restore Python 3.8 source installs, include offline test fixtures in the source archive, and verify installed artifacts outside the checkout.

## [2.0.0] - 2026-08-15

### Breaking

- Replaced v1 `IPWho.get_location` / `get_ip` / `get_me` with `IPWhoClient.lookup` / `me` / `bulk`.
- Import path is `from ipwho import IPWhoClient` (no longer `from src import IPWho`).
- Responses are the full `IpGeoResponse` payload (geo, timezone, flag, currency, connection, security, user-agent).

## [1.0.2]

Previous PyPI release of the v1 getters client.
