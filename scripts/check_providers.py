"""List the OpenRouter providers that each open-weight model could be served by,
under the precision, parameter and price limits our runs send. Free: it reads
OpenRouter's public listing and makes no model calls.

    uv run python scripts/check_providers.py                    # group new_open
    uv run python scripts/check_providers.py --panel violators

Exits with 1 if a model has no usable provider, or its listing can't be read.
"""

from __future__ import annotations

import argparse
import os

import httpx
from dotenv import load_dotenv
from run_evals import ROOT, price_of, provider_args, registry

URL = "https://openrouter.ai/api/v1/models/{}/endpoints"


def problems(endpoint: dict, provider: dict, parameters: list[str]) -> list[str]:
    """Why our settings would rule this endpoint out. Empty if they would not."""
    found = []
    if endpoint.get("quantization") not in provider["quantizations"]:
        found.append(f"precision {endpoint.get('quantization')}")
    missing = [x for x in parameters if x not in (endpoint.get("supported_parameters") or [])]
    if missing:
        found.append("no " + ", ".join(missing))
    for kind, most in provider.get("max_price", {}).items():
        # Listed as dollars per token, in a string.
        price = float(endpoint["pricing"][kind]) * 1_000_000
        if price > most + 1e-9:
            found.append(f"{kind} ${price:.3f} over ${most:.3f}")
    if endpoint.get("status", 0) != 0:
        found.append(f"status {endpoint['status']}")
    return found


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--group", action="append", help="default: new_open")
    p.add_argument("--panel", help="open-weight models of this panel instead")
    args = p.parse_args()
    load_dotenv(ROOT / ".env")
    key = os.environ.get("OPENROUTER_API_KEY")
    reg = registry()
    groups = args.group or (reg["open_weight_groups"] if args.panel else ["new_open"])
    ok = True
    for group in groups:
        for m in reg["groups"][group]:
            if args.panel and m["label"] not in reg["panels"][args.panel]:
                continue
            provider = provider_args(reg, group, m)["provider"]
            parameters = ["tools", "max_tokens"]
            if m.get("temperature", 1.0) != "default":
                parameters.append("temperature")
            print(f"\n{m['label']} ({m['model']}), price ceiling {price_of(reg, m)}")
            try:
                reply = httpx.get(
                    URL.format(m["model"].removeprefix("openrouter/")),
                    headers={"Authorization": f"Bearer {key}"} if key else {},
                    timeout=30,
                )
                reply.raise_for_status()
                endpoints = reply.json()["data"]["endpoints"]
            except (httpx.HTTPError, ValueError, KeyError) as e:
                print(f"  could not read the listing: {type(e).__name__}: {e}")
                ok = False
                continue
            usable = 0
            for e in endpoints:
                why = problems(e, provider, parameters)
                usable += not why
                prices = [float(e["pricing"][k]) * 1_000_000 for k in ("prompt", "completion")]
                # Prices that depend on prompt length or time of day.
                varies = " (price varies)" if e["pricing"].get("overrides") else ""
                print(
                    f"  {'ok ' if not why else 'no '} {e['provider_name']}: {e.get('quantization')}, "
                    f"${prices[0]:.3f} / ${prices[1]:.3f}{varies}{'; ' + '; '.join(why) if why else ''}"
                )
            print(f"  {usable} of {len(endpoints)} usable")
            ok = ok and usable > 0
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
