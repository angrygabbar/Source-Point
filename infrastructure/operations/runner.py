"""Execute a fixed lifecycle action from an app's production runner."""

import argparse
from collections import defaultdict
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import NamedTemporaryFile
from time import monotonic, sleep, time
from urllib.error import URLError
from urllib.request import Request, build_opener

from access import admin_ids, settings
from catalog import ACTIONS, APPLICATIONS, OWNER, PLATFORM, VERIFY
from github import NoRedirect
from store import Store


ROOT = Path.home() / ".config/sourcepoint/operations"
DOCKER = "/usr/local/bin/docker"
CONTEXT = "orbstack"
FORMAT = "{{.ID}}|{{.Name}}|{{.Config.Image}}|{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}"


def run(*args):
    return subprocess.check_output(args, text=True, timeout=100).strip()


def docker(*args):
    return run(DOCKER, "--context", CONTEXT, *args)


def marker(root, target):
    return root / "maintenance" / f"{target}.json"


def save(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, delete=False) as file:
        json.dump(value, file)
        temp = Path(file.name)
    temp.replace(path)


@contextmanager
def lock(root, target, exclusive=True):
    directory = root / "locks"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / target).open("a") as file:
        try:
            fcntl.flock(file, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("A lifecycle action is already running for this target.") from exc
        yield


def workload(app):
    allowed = {service for stage in app.services for service in stage}
    discovered = defaultdict(list)
    rows = docker("ps", "-a", "--no-trunc", "--filter", f"label=com.docker.compose.project={app.project}",
                  "--format", '{{.ID}}|{{.Label "com.docker.compose.service"}}')
    for row in rows.splitlines():
        identifier, service = row.split("|")
        if service in allowed and re.fullmatch(r"[a-f0-9]{64}", identifier):
            discovered[service].append(identifier)
    missing = allowed - discovered.keys()
    if missing:
        raise RuntimeError("Deployed workloads missing: " + ", ".join(sorted(missing)))
    return [[item for service in stage for item in discovered[service]] for stage in app.services]


def inspect(ids):
    records = []
    for line in docker("inspect", "--format", FORMAT, *ids).splitlines():
        identifier, name, image, state, health = line.split("|")
        records.append({"id": identifier, "name": name.lstrip("/"), "image": image, "state": state, "health": health})
    return records


def always_restart_ids(ids):
    output = docker("inspect", "--format", "{{.ID}}|{{.HostConfig.RestartPolicy.Name}}", *ids)
    return {line.split("|", 1)[0] for line in output.splitlines() if line.endswith("|always")}


def reachable(url):
    headers = {"User-Agent": "SourcePointHealth/1.0"}
    if url == APPLICATIONS["core"].probe:
        headers["X-Forwarded-Proto"] = "https"
    try:
        with build_opener(NoRedirect()).open(Request(url, headers=headers), timeout=4) as response:
            return response.status == 200
    except (URLError, TimeoutError):
        return False


def until(check, message, seconds=240):
    deadline = monotonic() + seconds
    while not check():
        if monotonic() >= deadline:
            raise RuntimeError(message)
        sleep(4)


def app_action(root, target, action, request_id):
    app = APPLICATIONS[target]
    stages = workload(app)
    ids = [identifier for stage in stages for identifier in stage]
    maintenance = marker(root, target)
    previous = json.loads(maintenance.read_text()) if maintenance.exists() else {}
    restore_policies = set(previous.get("always_restart_ids", [])) & set(ids)
    if action == "stop":
        restore_policies |= always_restart_ids(ids)
        plan = {"requested_at": int(time()), "request": request_id, "state": "stopping",
                "always_restart_ids": sorted(restore_policies)}
        save(maintenance, plan)
        if restore_policies:
            docker("update", "--restart", "unless-stopped", *sorted(restore_policies))
        for stage in reversed(stages):
            docker("stop", "--time", "25", *stage)
        until(lambda: all(row["state"] in ("created", "exited") for row in inspect(ids)), "A workload did not stop.")
        save(maintenance, {**plan, "state": "stopped"})
        return
    if action == "restart" and (previous or any(row["state"] != "running" for row in inspect(ids))):
        raise RuntimeError("Use Start to recover a stopped workload.")
    if action == "start" and previous:
        save(maintenance, {**previous, "state": "starting", "request": request_id})
    for stage in stages:
        command = ("restart", "--time", "25") if action == "restart" else ("start",)
        docker(*command, *stage)
        until(lambda: all(row["state"] == "running" and row["health"] in ("", "healthy")
                          for row in inspect(stage)), "A workload did not become ready.")
    save(root / "progress" / f"{target}.json", {"request": request_id, "state": "verifying"})
    if target == "commerce":
        # Check readiness on the gateway's own network namespace.
        gateway = stages[1][0]
        until(lambda: gateway_ready(gateway), "The Ecommerce gateway did not pass readiness.")
    if app.probe:
        until(lambda: reachable(app.probe), "The application did not pass its HTTP readiness check.")
    if action == "start":
        if restore_policies:
            docker("update", "--restart", "always", *sorted(restore_policies))
        maintenance.unlink(missing_ok=True)


def gateway_ready(container):
    try:
        docker("exec", container, "wget", "-q", "-T", "4", "-O", "/dev/null",
               "http://127.0.0.1:8081/actuator/health/readiness")
        return True
    except (subprocess.SubprocessError, OSError):
        return False


def launch_pid(label):
    info = run("/bin/launchctl", "print", f"gui/{os.getuid()}/{label}")
    match = re.search(r"^\s*pid = (\d+)\s*$", info, re.MULTILINE)
    return match[1] if match else None


def platform_restart(target):
    _, label, probe = PLATFORM[target]
    previous = launch_pid(label)
    run("/bin/launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{label}")
    if probe:
        until(lambda: reachable(probe), "The native service did not recover.", seconds=80)
    else:
        def launched():
            try:
                pid = launch_pid(label)
                return pid is not None and pid != previous
            except subprocess.SubprocessError:
                return False
        until(launched, "The collector did not start a new process.", seconds=25)


def restart_docker(root, request_id):
    maintenance = marker(root, "docker")
    save(maintenance, {"requested_at": int(time()), "request": request_id, "state": "restarting"})
    attempted_restart = False
    try:
        # Deploy jobs on other repositories run in separate Runner.Worker processes.
        workers = [path for path in run("/bin/ps", "-axo", "comm=").splitlines()
                   if path.strip().endswith("/bin/Runner.Worker")]
        if len(workers) != 1:
            raise RuntimeError("Docker restart requires an exclusive production runner. Wait for other jobs to finish.")
        stopped_ids = docker("ps", "-aq", "--filter", "status=exited").splitlines()
        if stopped_ids and always_restart_ids(stopped_ids):
            raise RuntimeError("Docker restart would bring back previously stopped workloads with the always restart policy.")
        previously_running = set(docker("ps", "--format", "{{.Names}}").splitlines())
        if not previously_running:
            raise RuntimeError("No running workloads were found to verify after the restart.")
        attempted_restart = True
        run("/usr/local/bin/orbctl", "restart", "docker")
        save(root / "progress" / "docker.json", {"request": request_id, "state": "verifying"})

        def workloads_restored():
            try:
                running = set(docker("ps", "--format", "{{.Names}}").splitlines())
                return previously_running <= running
            except (OSError, subprocess.SubprocessError):
                return False

        until(workloads_restored, "Some workloads did not return after the Docker restart.")
        maintenance.unlink()
    except (RuntimeError, OSError, subprocess.SubprocessError):
        # A failed restart requires an operator to inspect the runtime before releasing deploys.
        if not attempted_restart:
            maintenance.unlink(missing_ok=True)
        raise


def approve_request(root, target, action, request_id, actor, attempt, run_id):
    config = settings(root / "config.json")
    if actor.casefold() != config["github"]["bot_login"].casefold() or attempt != "1" or not run_id.isdecimal():
        raise RuntimeError("Submit the operation from the admin console.")
    row = Store(root).pending_request(request_id)
    if (not row or row["target"] != target or row["action"] != action
            or row["status"] == "requested" or row["user_id"] not in admin_ids(config)
            or target not in config["enabled_targets"]
            or (row["run_id"] is not None and row["run_id"] != int(run_id))):
        raise RuntimeError("The request has no matching active authorization from a console administrator.")


def verify_target(root, target, request_id):
    save(root / "progress" / f"{target}.json", {"request": request_id, "state": "verifying"})
    if target in APPLICATIONS:
        app = APPLICATIONS[target]
        stages = workload(app)
        rows = inspect([identifier for group in stages for identifier in group])
        if not rows or any(row["state"] != "running" or row["health"] not in ("", "healthy") for row in rows):
            raise RuntimeError("One or more deployed workloads are stopped or unhealthy.")
        if target == "commerce" and not gateway_ready(stages[1][0]):
            raise RuntimeError("The Ecommerce gateway did not pass readiness.")
        if app.probe and not reachable(app.probe):
            raise RuntimeError("The application did not pass its HTTP readiness check.")
        print(f"Verified {len(rows)} existing workload containers without changing them.", flush=True)
    elif target == "docker":
        docker("info", "--format", "{{.ServerVersion}}")
    else:
        _, label, probe = PLATFORM[target]
        if probe and not reachable(probe):
            raise RuntimeError("The native service did not pass its HTTP readiness check.")
        launch_pid(label)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("target", choices=[*APPLICATIONS, *PLATFORM])
    parser.add_argument("action", choices=(*ACTIONS, VERIFY))
    parser.add_argument("request_id")
    args = parser.parse_args()
    repo = APPLICATIONS[args.target].slug if args.target in APPLICATIONS else f"{OWNER}/Source-Point"
    if os.environ.get("GITHUB_REPOSITORY") != repo or os.environ.get("GITHUB_REF") != "refs/heads/main":
        parser.error("This operation must run from the owning repository's main branch.")
    if not re.fullmatch(r"[a-f0-9]{32}", args.request_id):
        parser.error("Expected a console request ID.")
    with lock(ROOT, "host", exclusive=args.target == "docker" and args.action != VERIFY), lock(ROOT, args.target):
        approve_request(ROOT, args.target, args.action, args.request_id, os.environ.get("GITHUB_ACTOR", ""),
                        os.environ.get("GITHUB_RUN_ATTEMPT", ""), os.environ.get("GITHUB_RUN_ID", ""))
        if args.action == VERIFY:
            verify_target(ROOT, args.target, args.request_id)
        elif args.target in APPLICATIONS:
            if marker(ROOT, "docker").exists():
                raise RuntimeError("Docker is in platform maintenance. Restore the runtime before changing an app.")
            app_action(ROOT, args.target, args.action, args.request_id)
        elif args.target == "docker" and args.action == "restart":
            restart_docker(ROOT, args.request_id)
        elif args.action == "restart":
            save(ROOT / "progress" / f"{args.target}.json", {"request": args.request_id, "state": "verifying"})
            platform_restart(args.target)
        else:
            parser.error("Only restart is supported for this platform service.")
    print(f"{args.target} {args.action} verified", flush=True)


if __name__ == "__main__":
    main()
