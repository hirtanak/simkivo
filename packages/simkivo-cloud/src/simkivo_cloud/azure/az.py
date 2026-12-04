"""The Azure CLI as an async function, and VM prices from the public Retail Prices API."""

from __future__ import annotations

import asyncio
import json
import shutil
from typing import Any

import httpx

from ..base import CloudError

RETAIL_PRICES = "https://prices.azure.com/api/retail/prices"


async def az(*args: str, parse: bool = True, timeout: float = 1800) -> Any:
    """Run `az ... -o json`; returns parsed JSON (or text). Errors carry az's own message, which
    never contains secrets (none are passed on the command line)."""
    if shutil.which("az") is None:
        raise CloudError("the Azure CLI (az) is not installed on the Simkivo server")
    cmd = ["az", *args, "--only-show-errors"] + (["-o", "json"] if parse else [])
    proc = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        raise CloudError(f"az {' '.join(args[:3])} timed out after {timeout:.0f} s") from None
    if proc.returncode:
        msg = (err or out).decode(errors="replace").strip().splitlines()
        raise CloudError(f"az {' '.join(args[:3])}: " + " ".join(msg[-3:])[:800])
    text = out.decode()
    return json.loads(text) if parse and text.strip() else text


_price_cache: dict[tuple[str, str, bool], float | None] = {}


async def vm_hourly_usd(region: str, sku: str, spot: bool = False,
                        client: httpx.AsyncClient | None = None) -> float | None:
    """Linux pay-as-you-go (or Spot) price per hour, or None if the API does not list it."""
    key = (region, sku, spot)
    if key in _price_cache:
        return _price_cache[key]
    flt = (f"serviceName eq 'Virtual Machines' and armRegionName eq '{region}' and "
           f"armSkuName eq '{sku}' and priceType eq 'Consumption'")
    own = client is None
    client = client or httpx.AsyncClient(timeout=20)
    try:
        for attempt in range(4):  # the API rate-limits bursts (429)
            r = await client.get(RETAIL_PRICES, params={"$filter": flt})
            if r.status_code == 429 or r.status_code >= 500:
                await asyncio.sleep(float(r.headers.get("retry-after", 2 ** attempt)))
                continue
            r.raise_for_status()
            break
        else:
            return None  # not cached: the next plan asks again
        items = r.json().get("Items", [])
    except httpx.HTTPError:
        return None  # unknown price: the plan says so instead of failing (not cached)
    finally:
        if own:
            await client.aclose()
    price = None
    for it in items:
        name = f"{it.get('productName', '')} {it.get('skuName', '')}"
        if "Windows" in name or "Low Priority" in name or ("Spot" in name) != spot:
            continue
        price = float(it["retailPrice"]) if price is None else min(price, float(it["retailPrice"]))
    _price_cache[key] = price
    return price
