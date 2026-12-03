"""Install the console and the shared maintenance runner via GitHub Actions."""

import json
from hashlib import sha256
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from access import settings
from catalog import APPLICATIONS
from github import API, GitHub, json_request
from runner import ROOT


SOURCE = Path(__file__).parent
BASE = "http://127.0.0.1:3388"
TAILSCALE = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
LABEL = "com.sourcepoint.operations"
FILES = ("access.py", "catalog.py", "runner.py", "console.py", "github.py", "store.py", "telemetry.py", "static")


def command(*args, check=True):
    return subprocess.run(args, check=check, timeout=25, text=True, capture_output=True)


def check_serve(origin):
    host = origin.split("://", 1)[1]
    status = json.loads(command(TAILSCALE, "status", "--json").stdout)
    if status.get("Self", {}).get("DNSName", "").rstrip(".") != host.rsplit(":", 1)[0]:
        raise SystemExit("The configured origin does not match this Mac's Tailscale name.")
    if status.get("BackendState") != "Running" or host.rsplit(":", 1)[0] not in status.get("CertDomains", []):
        raise SystemExit("Enable Tailscale HTTPS on this Mac.")
    config = json.loads(command(TAILSCALE, "serve", "status", "--json").stdout)
    if config.get("AllowFunnel", {}).get(host):
        raise SystemExit("Port 8443 is configured for public Funnel.")
    endpoint = config.get("Web", {}).get(host)
    if endpoint:
        target = endpoint.get("Handlers", {})
        if set(target) != {"/"} or target["/"].get("Proxy", "").rstrip("/") != BASE:
            raise SystemExit("Port 8443 already serves another resource.")
        return True
    if "8443" in config.get("TCP", {}):
        raise SystemExit("Port 8443 already serves another resource.")
    return False


def release(version):
    parent = ROOT / "releases"
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = parent / version
    if not path.exists():
        with TemporaryDirectory(prefix="stage-", dir=parent) as directory:
            stage = Path(directory)
            for name in FILES:
                source = SOURCE / name
                if source.is_dir():
                    shutil.copytree(source, stage / name)
                else:
                    shutil.copy2(source, stage / name)
            stage.replace(path)
    current = ROOT / "current"
    swap = ROOT / f"next-{os.getpid()}"
    swap.symlink_to(path, target_is_directory=True)
    swap.replace(current)


def launch():
    plist = Path.home() / f"Library/LaunchAgents/{LABEL}.plist"
    plist.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "Label": LABEL,
        "ProgramArguments": ["/usr/bin/python3", str(ROOT / "current/console.py")],
        "KeepAlive": True,
        "RunAtLoad": True,
        "WorkingDirectory": str(ROOT),
        "StandardOutPath": str(ROOT / "console.log"),
        "StandardErrorPath": str(ROOT / "console-error.log"),
        "ThrottleInterval": 10,
    }
    plist.write_bytes(plistlib.dumps(payload))
    domain = f"gui/{os.getuid()}"
    service = f"{domain}/{LABEL}"
    previous = command("/bin/launchctl", "print", service, check=False)
    match = re.search(r"^\s*pid = (\d+)\s*$", previous.stdout, re.MULTILINE)
    command("/bin/launchctl", "bootout", service, check=False)
    for _ in range(15):
        running = False
        if match:
            try:
                os.kill(int(match[1]), 0)
                running = True
            except ProcessLookupError:
                pass
        if not running and command("/bin/launchctl", "print", service, check=False).returncode:
            break
        sleep(1)
    else:
        raise SystemExit("The previous console process did not stop.")
    for _ in range(8):
        result = command("/bin/launchctl", "bootstrap", domain, str(plist), check=False)
        if result.returncode == 0:
            break
        sleep(2)
    else:
        raise SystemExit("The console LaunchAgent did not start: " + result.stderr.strip())
    for _ in range(15):
        try:
            with urlopen(BASE + "/healthz", timeout=2) as response:
                if response.status != 200:
                    continue
            try:
                with urlopen(BASE + "/api/overview", timeout=2):
                    raise SystemExit("The native console exposed application telemetry without a login.")
            except HTTPError as error:
                if error.code == 401:
                    return
                raise
        except (OSError, URLError):
            pass
        sleep(1)
    raise SystemExit("The native console did not become ready.")


def provision(bundle):
    payload = json.loads(bundle)
    private_key = payload.pop("private_key")
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    key_file = ROOT / f"github-app-{sha256(private_key.encode()).hexdigest()[:16]}.pem"
    with NamedTemporaryFile("w", dir=ROOT, delete=False) as key:
        key.write(private_key)
    Path(key.name).replace(key_file)
    payload["github"]["private_key_file"] = str(key_file)
    with NamedTemporaryFile("w", dir=ROOT, delete=False) as draft:
        json.dump(payload, draft)
    path = Path(draft.name)
    try:
        config = settings(path)
        client = GitHub(config)
        installed = json_request(API + "/installation/repositories?per_page=100", client.token())
        scope = {item["full_name"].casefold() for item in installed["repositories"]}
        missing = [app.slug for key, app in APPLICATIONS.items() if key in config["enabled_targets"] and app.slug.casefold() not in scope]
        if missing:
            raise SystemExit("GitHub App installation is missing " + ", ".join(missing))
        path.replace(ROOT / "config.json")
    finally:
        path.unlink(missing_ok=True)


def main():
    if sys.platform != "darwin" or os.environ.get("GITHUB_REPOSITORY") != "angrygabbar/Source-Point":
        raise SystemExit("Install the console from the SourcePoint Mac mini runner.")
    version = os.environ.get("GITHUB_SHA", "")
    if not re.fullmatch("[a-f0-9]{40}", version):
        raise SystemExit("Missing workflow revision.")
    os.umask(0o077)
    config_path = ROOT / "config.json"
    expose = os.environ.get("OPS_EXPOSE") == "1"
    if os.environ.get("OPS_CONFIGURE") == "1":
        bundle = os.environ.get("OPS_CONFIG_BUNDLE")
        if not bundle:
            raise SystemExit("The production configuration secret is missing.")
        provision(bundle)
    config = None
    if config_path.is_file():
        config = settings(config_path)
        GitHub(config).token()
    if expose and config is None:
        raise SystemExit("Configure the GitHub App and authorized users before enabling private access.")
    configured = check_serve(config["origin"]) if expose else False
    release(version)
    if config:
        launch()
    if expose and not configured:
        command(TAILSCALE, "serve", "--bg", "--https=8443", BASE)
        if not check_serve(config["origin"]):
            raise SystemExit("The private console listener was not configured.")
    print("Installed SourcePoint Operations runner and console files.")
    if expose:
        print(f"Private Operations Console: {config['origin']}")


if __name__ == "__main__":
    main()
