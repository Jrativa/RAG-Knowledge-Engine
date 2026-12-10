"""Provision a local workspace without printing its operator credential."""

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import quote, urlsplit
from uuid import UUID

import httpx


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--credential-file", required=True, type=Path)
    parser.add_argument("--external-ref", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--initial-admin-user-id", type=UUID)
    args = parser.parse_args()

    url = urlsplit(args.base_url)
    loopback = url.scheme == "http" and url.hostname in {
        "localhost",
        "127.0.0.1",
        "::1",
    }
    if not (url.scheme == "https" or loopback) or not url.hostname or url.username:
        parser.error("Supply an HTTPS base URL or a loopback HTTP URL")

    body = {
        "name": args.name,
        "initial_admin_user_id": (
            str(args.initial_admin_user_id) if args.initial_admin_user_id else None
        ),
        "service_account": {"name": "Connector", "allowed_scopes": ["workspace:read"]},
    }
    try:
        credential = args.credential_file.read_text(encoding="ascii").strip()
        with httpx.Client(
            base_url=args.base_url,
            follow_redirects=False,
            trust_env=False,
            timeout=10,
        ) as api:
            response = api.put(
                f"/v1/admin/provisioned-workspaces/{quote(args.external_ref, safe='')}",
                headers={"Authorization": f"Bearer {credential}"},
                json=body,
            )
            response.raise_for_status()
        result = response.json()
        print(
            json.dumps(
                {
                    "status": response.status_code,
                    "workspace_id": str(UUID(result["workspace_id"])),
                    "service_account_id": str(UUID(result["service_account_id"])),
                }
            )
        )
    except httpx.HTTPStatusError as error:
        print(
            f"Provisioning failed with HTTP {error.response.status_code}",
            file=sys.stderr,
        )
        return 1
    except (OSError, ValueError, TypeError, KeyError, httpx.RequestError):
        print("Provisioning request could not be completed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
