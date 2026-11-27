"""Write .env.container: the environment for the assistant's container (local `docker run --env-file`).

Values come from the HW3 .env and the local Hermes .env and are never printed. The same names are
what the Cloud Run deployment stores in Secret Manager. The container uses the production Telegram bot, so it never
competes with the local development gateway, which polls the test bot.

If API_SERVER_KEY (graders' key for the Hermes API server, at least 16 characters) is missing from
the HW3 .env, a random one is generated and appended there; give it to graders via Brightspace.

Usage: python3 scripts/make_container_env.py [--hermes-env ~/.a3-hermes/home/.env]
"""
import argparse
import json
import os
import secrets
import shutil
import subprocess

HW3 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAILSCALE_CLI = ["/Applications/Tailscale.app/Contents/MacOS/Tailscale", "tailscale"]


def read_env(path):
    values = {}
    if not os.path.exists(path):
        return values
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def laptop_dns_name():
    """MagicDNS name of this laptop from `tailscale status --json` (Self.DNSName), or None."""
    for cli in TAILSCALE_CLI:
        if not (os.path.exists(cli) or shutil.which(cli)):
            continue
        try:
            out = subprocess.run([cli, "status", "--json"], capture_output=True, text=True, timeout=10)
            return (json.loads(out.stdout).get("Self") or {}).get("DNSName", "").rstrip(".") or None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            continue
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hermes-env", default=os.path.expanduser("~/.a3-hermes/home/.env"))
    ap.add_argument("--out", default=os.path.join(HW3, ".env.container"))
    args = ap.parse_args()
    hw3_path = os.path.join(HW3, ".env")
    hw3, hermes = read_env(hw3_path), read_env(args.hermes_env)

    if len(hw3.get("API_SERVER_KEY", "")) < 16:
        with open(hw3_path, "a", encoding="utf-8") as f:
            f.write(f"\n# Hermes API server key for graders; give it via Brightspace, never commit it.\n"
                    f"API_SERVER_KEY={secrets.token_urlsafe(32)}\n")
        hw3 = read_env(hw3_path)
        print("generated API_SERVER_KEY and appended it to .env")

    laptop = laptop_dns_name()
    env = {
        # secrets
        "NVIDIA_API_KEY": hw3.get("NVIDIA_API_KEY"),
        "TELEGRAM_BOT_TOKEN": hw3.get("TELEGRAM_BOT_TOKEN_PROD"),
        "TAVILY_API_KEY": hermes.get("TAVILY_API_KEY") or hw3.get("TAVILY_API_KEY"),
        "GMAIL_ADDRESS": hermes.get("GMAIL_ADDRESS"),
        "GMAIL_APP_PASSWORD": hermes.get("GMAIL_APP_PASSWORD"),
        "CALENDAR_ICS_URL": hermes.get("CALENDAR_ICS_URL"),
        "TAILSCALE_AUTHKEY": hw3.get("TAILSCALE_AUTHKEY"),
        "API_SERVER_KEY": hw3.get("API_SERVER_KEY"),
        # identifiers and settings
        "TELEGRAM_ALLOWED_USERS": hw3.get("TELEGRAM_USER_ID"),
        "TELEGRAM_HOME_CHANNEL": hw3.get("TELEGRAM_USER_ID"),  # a private chat's id is the user's id
        "A3_EMAIL_ALLOWLIST": hermes.get("A3_EMAIL_ALLOWLIST"),
        "ROUTER_LOCAL_BASE": f"http://{laptop}:11434" if laptop else None,
        "ROUTER_LOCAL_MODEL": hw3.get("ROUTER_LOCAL_MODEL") or "gemma4-a3:e2b",
        "ROUTER_SOCKS_PROXY": "127.0.0.1:1055",
        "ROUTER_RATELIMIT_FLAG": "/mnt/agent-state/simulate_ratelimit",
        "TAILSCALE_HOSTNAME": "a3-agent",
    }
    missing = sorted(k for k, v in env.items() if not v)
    fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        for key, value in env.items():
            if value:
                f.write(f"{key}={value}\n")
    print(f"wrote {os.path.relpath(args.out, HW3)} with {len(env) - len(missing)} variables (values not shown)")
    if laptop:
        print(f"ROUTER_LOCAL_BASE points at this laptop's MagicDNS name ({laptop.split('.')[0]}.<tailnet>)")
    if missing:
        print("MISSING:", ", ".join(missing))


if __name__ == "__main__":
    main()
