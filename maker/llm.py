"""Use the existing Cloudflare Workers AI account for JSON topic packs."""
import json
import os
import time

import requests

MODELS = ["@cf/meta/llama-3.3-70b-instruct-fp8-fast", "@cf/meta/llama-4-scout-17b-16e-instruct",
          "@cf/meta/llama-3.1-8b-instruct-fast"]


def generate_json(prompt, schema, max_tokens=4096):
    account = os.environ["CF_ACCOUNT_ID"]
    token = os.environ["CF_API_TOKEN"]
    errors = []
    for model in MODELS:
        url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{model}"
        for attempt in range(3):
            r = requests.post(
                url,
                headers={"Authorization": f"Bearer {token}"},
                json={"messages": [{"role": "user", "content": prompt}],
                      "response_format": {"type": "json_schema", "json_schema": schema},
                      "max_tokens": max_tokens},
                timeout=240,
            )
            if r.status_code == 200 and r.json().get("success"):
                result = r.json()["result"]["response"]
                return json.loads(result) if isinstance(result, str) else result
            msg = f"{model}: {r.status_code} {r.text[:300]}"
            print("   text generation:", msg, flush=True)
            errors.append(msg)
            if r.status_code in (400, 404):
                break
            time.sleep(20 * (attempt + 1))
    raise RuntimeError("Cloudflare text generation failed: " + " | ".join(errors[-3:]))
