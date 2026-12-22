"""Use the existing Cloudflare Workers AI account for JSON topic packs."""
import json
import os

import requests

MODEL = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"


def generate_json(prompt, schema, max_tokens=4096):
    account = os.environ["CF_ACCOUNT_ID"]
    token = os.environ["CF_API_TOKEN"]
    url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{MODEL}"
    r = requests.post(
        url,
        headers={"Authorization": f"Bearer {token}"},
        json={"messages": [{"role": "user", "content": prompt}],
              "response_format": {"type": "json_schema", "json_schema": schema},
              "max_tokens": max_tokens},
        timeout=180,
    )
    r.raise_for_status()
    body = r.json()
    if not body.get("success"):
        raise RuntimeError(f"Cloudflare text generation failed: {body.get('errors', [])}")
    result = body["result"]["response"]
    return json.loads(result) if isinstance(result, str) else result
