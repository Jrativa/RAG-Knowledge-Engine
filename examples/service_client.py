"""Read a bound workspace with a service account bearer key."""

import argparse
import json
import os
import sys
from urllib.parse import urlsplit
from uuid import UUID

import httpx


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8001")
    arguments = parser.parse_args()
    api_key = os.environ.get("KE_SERVICE_API_KEY")
    if not api_key:
        parser.error("Set KE_SERVICE_API_KEY in the command environment")
    url = urlsplit(arguments.base_url)
    loopback_http = url.scheme == "http" and url.hostname in {
        "127.0.0.1",
        "::1",
        "localhost",
    }
    if not (url.scheme == "https" or loopback_http) or not url.hostname or url.username:
        parser.error("Supply an HTTPS base URL or a loopback HTTP URL")

    try:
        with httpx.Client(
            base_url=arguments.base_url,
            headers={"Authorization": f"Bearer {api_key}"},
            follow_redirects=False,
            trust_env=False,
            timeout=5.0,
        ) as client:
            profile = client.get("/v1/me")
            profile.raise_for_status()
            identity = profile.json()
            workspace_id = UUID(identity["workspace_id"])
            response = client.get(f"/v1/workspaces/{workspace_id}")
            response.raise_for_status()
            workspace = response.json()
    except httpx.HTTPStatusError as error:
        print(f"Request failed with HTTP {error.response.status_code}", file=sys.stderr)
        return 1
    except (httpx.RequestError, KeyError, ValueError, TypeError):
        print("Could not read the service account workspace", file=sys.stderr)
        return 1

    print(json.dumps({"workspace_id": str(workspace_id), "name": workspace["name"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
