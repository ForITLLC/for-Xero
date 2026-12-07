"""Apply or qualify the one existing Xero Connector rollback package."""

import argparse
from datetime import datetime, timezone
import hashlib
import hmac
import json
import subprocess
from urllib.parse import urlsplit
from urllib.request import urlopen


SITE = (
    "https://management.azure.com/subscriptions/147a19b0-f6a7-4b0b-89e9-49f4aabd1435"
    "/resourceGroups/rg-forit-xero/providers/Microsoft.Web/sites/forit-xero-mcp"
)
VAULT = "https://forit-xero-mcp-kv.vault.azure.net/secrets/connector-package-cutover-851?api-version=7.4"
SETTING = "WEBSITE_RUN_FROM_PACKAGE"
INCUMBENT = "4cb514c948a22b179bb97bba9c506e64b6d2d628"


def exit_if(condition, reason):
    if condition:
        raise SystemExit(reason)


def rest(method, url, permission, body=None):
    args = ["az", "rest", "--only-show-errors", "-o", "json", "--method", method, "--uri", url]
    if url == VAULT:
        args.extend(("--resource", "https://vault.azure.net"))
    if body is not None:
        args.extend(("--headers", "Content-Type=application/json", "--body", "@/dev/stdin"))
    try:
        reply = subprocess.run(args, input=json.dumps(body).encode() if body is not None else b"",
                               capture_output=True, timeout=50, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise SystemExit(f"{permission} command outcome unknown") from None
    exit_if(reply.returncode != 0, f"{permission} refused by Azure (exit {reply.returncode})")
    try:
        return json.loads(reply.stdout)
    except (TypeError, ValueError):
        raise SystemExit(f"{permission} returned invalid metadata") from None


def read_settings():
    return rest("post", SITE + "/config/appsettings/list?api-version=2024-04-01", "Connector settings read")["properties"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("check", "restore"))
    args = parser.parse_args()
    blob = rest("get", VAULT, "Sealed rollback read")
    url = blob["value"]
    tag = blob["tags"]
    exit_if(urlsplit(url).scheme != "https" or not urlsplit(url).hostname, "Invalid protected rollback package")
    measured = hashlib.sha256(url.encode()).hexdigest()
    exit_if(tag.get("source") != "forit-xero-mcp/WEBSITE_RUN_FROM_PACKAGE"
            or not hmac.compare_digest(tag.get("sha256", ""), measured), "Protected rollback provenance mismatch")
    before = read_settings()
    if args.mode == "check":
        exit_if(not hmac.compare_digest(before.get(SETTING, ""), url),
                "The preserved rollback differs from the serving package setting")
        with urlopen("https://forit-xero-mcp.azurewebsites.net/api/version", timeout=15) as response:
            source = json.load(response).get("sha")
        exit_if(source != INCUMBENT, "The existing production source changed")
    else:
        exit_if(before.get(SETTING) != "1", "Restore requires the switched local-package mode")
        expected = before | {SETTING: url}
        rest("put", SITE + "/config/appsettings?api-version=2024-04-01", "Connector restore", {"properties": expected})
        exit_if(read_settings() != expected, "Restored app settings could not be verified")
    print(json.dumps({"utc": datetime.now(timezone.utc).isoformat(), "mode": args.mode, "verified": True}))


if __name__ == "__main__":
    main()
