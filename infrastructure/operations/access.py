"""Production console settings and the immutable GitHub identity allowlist."""

import json
import re

from catalog import APPLICATIONS, PLATFORM


def admin_ids(config):
    if "admin_github_ids" in config:
        return set(config["admin_github_ids"])
    return {identifier for identifier, access in config.get("users", {}).items()
            if access.get("role") == "platform_admin"}


def settings(path):
    if path.stat().st_mode & 0o077:
        raise ValueError("Console configuration must be a 0600 file.")
    config = json.loads(path.read_text())
    if not re.fullmatch(r"https://[a-z0-9.-]+\.ts\.net:8443", config["origin"]):
        raise ValueError("Set origin to the private Tailscale HTTPS URL on port 8443.")
    if not set(config["enabled_targets"]) <= APPLICATIONS.keys() | PLATFORM.keys():
        raise ValueError("Unknown production target.")
    admins = admin_ids(config)
    if not admins or any(not isinstance(identifier, str) or not re.fullmatch(r"[1-9][0-9]*", identifier)
                         for identifier in admins):
        raise ValueError("Configure at least one administrator by numeric GitHub user ID.")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*\[bot\]", config["github"].get("bot_login", ""), re.I):
        raise ValueError("Configure the installed GitHub App's bot login.")
    config["admin_github_ids"] = sorted(admins)
    return config
