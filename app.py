#!/usr/bin/env python3
"""NobleHost startup shim for llms.py (ServiceStack/llms).

The panel runs `python app.py`. This shim prepares llms.py's home
directory and then execs the installed `llms` console script:

    llms --serve <port>

What it does, in order:
  1. Loads KEY=VALUE pairs from llms.env in this directory (same pattern
     as the earlier webui.env). Values already present in the environment
     win. llms.env is NEVER committed to git (see .gitignore).
  2. Makes sure HOME points at the container home (/home/container) so
     llms.py's data dir is ~/.llms and survives restarts.
  3. On first boot, copies the shipped llms.json / providers.json /
     providers-extra.json into ~/.llms if they are missing, so the first
     start needs no download from GitHub/models.dev. It also syncs the
     shipped extensions/ directory into ~/.llms/extensions/ (overwriting
     when the shipped copy changed), so the relay admin page is
     installed on that same boot.
  4. Self-healing provider state: llms.py disables (and saves as
     disabled) any provider whose API key is missing when the server
     starts. If you add a key later and restart, this step re-enables
     every provider whose required env vars are now present, so a
     previously auto-disabled provider comes back by itself.
  5. Admin bootstrap: if LLMS_ADMIN_USER / LLMS_ADMIN_PASSWORD are set
     in the environment and that user does not exist yet, creates the
     account (username "admin" automatically gets the Admin role).
     Passwords are stored only as salted SHA-256 hashes, in the same
     format `llms --adduser` writes. If no admin password is set, the
     server still starts but prints a loud warning: add the password
     BEFORE you put real API keys in, or anyone with the URL can spend
     them.
  6. Execs `llms --serve <port>` (port from PORT / SERVER_PORT env,
     default 31163). The server binds 0.0.0.0 by itself.
"""

import hashlib
import json
import os
import secrets
import shutil
import sys
import time

APP_DIR = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("PORT") or os.environ.get("SERVER_PORT") or 31163)

SHIPPED_CONFIGS = ("llms.json", "providers.json", "providers-extra.json")


def log(msg):
    print(f"[llms-chat] {msg}", flush=True)


def load_env_file(path):
    """Load KEY=VALUE lines into os.environ (existing vars win)."""
    if not os.path.exists(path):
        return False
    loaded = []
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            # strip surrounding quotes if present
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if key and key not in os.environ:
                os.environ[key] = value
                loaded.append(key)
    if loaded:
        log(f"loaded {len(loaded)} var(s) from llms.env")
    return True


def ensure_home():
    home = os.environ.get("HOME")
    if not home or not os.path.isdir(home):
        for candidate in ("/home/container", os.path.expanduser("~")):
            if candidate and os.path.isdir(candidate):
                home = candidate
                break
        else:
            home = APP_DIR
        os.environ["HOME"] = home
    return home


def llms_home():
    override = os.environ.get("LLMS_HOME")
    if override:
        return override
    return os.path.join(ensure_home(), ".llms")


def sync_extensions(home):
    """Copy shipped llms.py extensions into ~/.llms/extensions/.

    Overwrites when the shipped file differs, so extension updates in
    the repo take effect on the next restart. Runs before the server
    starts, so the extension is picked up on that same boot.
    """
    src_root = os.path.join(APP_DIR, "extensions")
    if not os.path.isdir(src_root):
        return
    dest_root = os.path.join(home, "extensions")
    for dirpath, _dirnames, filenames in os.walk(src_root):
        rel_dir = os.path.relpath(dirpath, src_root)
        for name in filenames:
            src = os.path.join(dirpath, name)
            dest = os.path.join(dest_root, rel_dir, name)
            try:
                with open(src, "rb") as f:
                    wanted = f.read()
            except OSError as exc:
                log(f"WARNING: could not read shipped extension {src}: {exc}")
                continue
            current = None
            if os.path.exists(dest):
                try:
                    with open(dest, "rb") as f:
                        current = f.read()
                except OSError:
                    current = None
            if current != wanted:
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "wb") as f:
                    f.write(wanted)
                log(f"installed extension {os.path.join(rel_dir, name)}")


def seed_configs(home):
    os.makedirs(home, exist_ok=True)
    for name in SHIPPED_CONFIGS:
        dest = os.path.join(home, name)
        src = os.path.join(APP_DIR, name)
        if not os.path.exists(dest) and os.path.exists(src):
            shutil.copyfile(src, dest)
            log(f"seeded {name} into {home}")


def provider_required_env(entry):
    """Env vars a provider entry needs (from `env` list / `$VAR` api_key)."""
    required = []
    for var in entry.get("env") or []:
        if isinstance(var, str) and var:
            required.append(var)
    api_key = entry.get("api_key")
    if isinstance(api_key, str) and api_key.startswith("$"):
        required.append(api_key[1:])
    return required


def reenable_configured_providers(home):
    """Re-enable providers whose keys are now present (see module doc)."""
    path = os.path.join(home, "llms.json")
    if not os.path.exists(path):
        return
    try:
        with open(path, encoding="utf-8") as f:
            config = json.load(f)
    except Exception as exc:  # noqa: BLE001 - never block startup on this
        log(f"WARNING: could not read {path}: {exc}")
        return
    providers = config.get("providers") or {}
    changed = []
    for pid, entry in providers.items():
        if not isinstance(entry, dict):
            continue
        required = provider_required_env(entry)
        if not required:
            continue  # local/keyless providers: leave as shipped
        if all(os.environ.get(var) for var in required):
            if not entry.get("enabled"):
                entry["enabled"] = True
                changed.append(pid)
    if changed:
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(config, f, indent=2)
            log(f"re-enabled providers with keys present: {', '.join(changed)}")
        except Exception as exc:  # noqa: BLE001
            log(f"WARNING: could not save {path}: {exc}")


def hash_password(password, salt=None):
    if salt is None:
        salt = secrets.token_hex(16)
    digest = hashlib.sha256((salt + password).encode("utf-8")).hexdigest()
    return f"{salt}:{digest}"


def bootstrap_admin(home):
    user = os.environ.get("LLMS_ADMIN_USER")
    password = os.environ.get("LLMS_ADMIN_PASSWORD")
    users_path = os.path.join(home, "user", "default", "credentials", "users.json")
    users = {}
    if os.path.exists(users_path):
        try:
            with open(users_path, encoding="utf-8") as f:
                users = json.load(f) or {}
        except Exception as exc:  # noqa: BLE001
            log(f"WARNING: could not read {users_path}: {exc}")
            users = {}
    if not users and not password:
        log("WARNING: no users exist and LLMS_ADMIN_PASSWORD is not set.")
        log("WARNING: the chat will be OPEN to anyone with the URL.")
        log("WARNING: set LLMS_ADMIN_USER/LLMS_ADMIN_PASSWORD in llms.env")
        log("WARNING: and restart BEFORE adding real API keys.")
        return
    if user and password and user not in users:
        users[user] = {
            "password_hash": hash_password(password),
            "created": time.time(),
            "roles": ["Admin"] if user == "admin" else [],
        }
        os.makedirs(os.path.dirname(users_path), exist_ok=True)
        with open(users_path, "w", encoding="utf-8") as f:
            json.dump(users, f, indent=2)
        log(f"created user '{user}' (Admin)" if user == "admin" else f"created user '{user}'")


def find_llms_binary():
    found = shutil.which("llms")
    if found:
        return found
    for candidate in (
        os.path.join(os.path.expanduser("~"), ".local", "bin", "llms"),
        "/home/container/.local/bin/llms",
    ):
        if os.path.exists(candidate):
            return candidate
    return None


def main():
    load_env_file(os.path.join(APP_DIR, "llms.env"))
    os.environ.setdefault("LLMS_ENV_FILE", os.path.join(APP_DIR, "llms.env"))
    home = llms_home()
    os.environ.setdefault("LLMS_HOME", home)
    seed_configs(home)
    sync_extensions(home)
    reenable_configured_providers(home)
    bootstrap_admin(home)

    binary = find_llms_binary()
    if not binary:
        print("[llms-chat] ERROR: `llms` is not installed.", file=sys.stderr)
        print("[llms-chat] Check that requirements.txt was installed at deploy time.",
              file=sys.stderr)
        return 1

    log(f"starting llms --serve {PORT} (LLMS_HOME={home})")
    # Replace this process so signals from the panel reach the server.
    os.execvpe(binary, [binary, "--serve", str(PORT)], os.environ)
    return 1  # only reached if exec fails


if __name__ == "__main__":
    sys.exit(main())
