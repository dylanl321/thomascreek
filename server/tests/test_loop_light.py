"""Small loop holds after a start (Dec 23 2026 stalls): an address check built a TLS context each time, and a
certification lookup decoded TMDB's answer on the loop."""

from __future__ import annotations

import asyncio

import httpx

from hub import iptvaddr, kidcerts


def test_address_checks_share_one_tls_context(monkeypatch):
    made: list[int] = []
    real = httpx.create_ssl_context

    def counted(*a, **kw):
        made.append(1)
        return real(*a, **kw)

    monkeypatch.setattr(httpx, "create_ssl_context", counted)
    monkeypatch.setattr(iptvaddr, "_TLS", [])
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"user_info": {}}))
    for _ in range(3):
        ok, _why = asyncio.run(iptvaddr.check("http://provider.test", "u", "p", transport=transport))
        assert ok
    assert iptvaddr._tls() is iptvaddr._tls()
    assert len(made) == 1


def test_a_certification_answer_is_decoded_off_the_loop(monkeypatch):
    handed: list[str] = []
    real = asyncio.to_thread

    async def to_thread(fn, *a, **kw):
        handed.append(getattr(fn, "__name__", ""))
        return await real(fn, *a, **kw)

    monkeypatch.setattr(kidcerts.asyncio, "to_thread", to_thread)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"results": []}))) as client:
            return await kidcerts._get(client, "/movie/1/release_dates", {})

    assert asyncio.run(run()) == {"results": []}
    assert handed == ["json"]
