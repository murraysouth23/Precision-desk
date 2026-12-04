from __future__ import annotations

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential_jitter


def make_client(timeout: float = 15.0) -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(timeout),
        headers={"User-Agent": "grok-trading-desk/0.2"},
        follow_redirects=True,
    )


@retry(stop=stop_after_attempt(3), wait=wait_exponential_jitter(max=4))
def get_json(client: httpx.Client, url: str, params: dict | None = None) -> dict | list:
    resp = client.get(url, params=params)
    resp.raise_for_status()
    return resp.json()
