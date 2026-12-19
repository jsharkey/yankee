#!/usr/bin/env python3
"""Walk one ESPHome node from an OTA password (or no OTA auth) to OTA
encryption, asking before every step.

Run it in the venv that has `esphome` (2026.11 or newer), from the directory
that holds the node's YAML and secrets.yaml:

    cd mahog/esphome && python3 ../../common/tools/ota_migrate.py mitsu-n-bed.yaml --device 192.168.1.50

What it does:
  1. Reads the node's config and finds the one file holding its `ota:` block
     (usually common.yaml).
  2. Checks the live device, without sending firmware:
     - over the api, with the api key: that it is the node this YAML builds
       (name, MAC, ESPHome version);
     - on the OTA port: whether it offers encryption, accepts the api key,
       and still asks for the OTA password.
  3. Picks the upload that the running firmware will accept, and shows the
     temporary `ota:` block it would use.
  4. Compiles, then uploads to --device only.
  5. Waits for the device to come back and checks that it now runs the new
     build and takes encrypted OTA with the api key and no password.

The edited `ota:` block is always put back at the end (a copy is kept in
<file>.ota-migrate-backup while it runs). Once every node is migrated, commit
`encryption: {}` in common.yaml for good.

Nothing is flashed without a typed confirmation, and anything unexpected
(wrong name, other key, older local ESPHome) needs the node name typed in.
"""

import argparse
import asyncio
import contextlib
import ipaddress
from pathlib import Path
import re
import socket
import subprocess
import sys
import time

from esphome import espota2
from esphome.components.noise import static_encryption_key
from esphome.config import read_config
from esphome.const import CONF_API, CONF_PORT, __version__ as LOCAL_VERSION
from esphome.core import CORE

BACKUP_SUFFIX = ".ota-migrate-backup"
OTA_TIMEOUT = 10.0
COME_BACK_TIMEOUT = 240.0

FINAL_BLOCK = """ota:
  - platform: esphome
    encryption: {}
"""


# --- talking to the user ---------------------------------------------------


def say(msg: str = "") -> None:
    print(msg, flush=True)


def step(title: str) -> None:
    say(f"\n=== {title} ===")


def ask(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:  # no terminal answer counts as no
        say()
        return ""


def confirm(question: str) -> bool:
    while True:
        answer = ask(f"{question} [y/N] ").strip().lower()
        if answer in ("y", "yes"):
            return True
        if answer in ("", "n", "no"):
            return False


def confirm_shady(reason: str, node: str) -> bool:
    say(f"\n!!! {reason}")
    answer = ask(f"Type the node name '{node}' to go on anyway, anything else stops: ")
    return answer.strip() == node


class Stop(Exception):
    """Stop here; nothing more is changed."""


# --- the config side -------------------------------------------------------


def load_config(path: Path) -> dict:
    CORE.reset()
    CORE.config_path = path.resolve()
    config = read_config({}, skip_external_update=True)
    if config is None:
        raise Stop("esphome could not read this config (see the errors above)")
    CORE.config = config
    return config


_INCLUDE = re.compile(r"!include\s+(?:\{[^}]*?file:\s*)?([^\s,{}#]+)")


def config_files(path: Path) -> list[Path]:
    """The YAML file and everything it includes, depth first."""
    seen: list[Path] = []

    def walk(p: Path) -> None:
        p = p.resolve()
        if p in seen or not p.is_file():
            return
        seen.append(p)
        for name in _INCLUDE.findall(p.read_text()):
            walk(p.parent / name)

    walk(path)
    return seen


def find_ota_block(lines: list[str]) -> tuple[int, int] | None:
    """Start and end line of the top-level `ota:` block, trailing blanks left out."""
    for i, line in enumerate(lines):
        if re.match(r"ota:\s*(#.*)?$", line):
            j = i + 1
            while j < len(lines) and (lines[j][:1] in (" ", "\t") or not lines[j].strip()):
                j += 1
            while j > i + 1 and not lines[j - 1].strip():
                j -= 1
            return i, j
    return None


class OtaBlock:
    def __init__(self, path: Path):
        self.path = path
        self.text = path.read_text()
        self.lines = self.text.splitlines(keepends=True)
        span = find_ota_block(self.lines)
        assert span is not None
        self.start, self.end = span
        self.block = "".join(self.lines[self.start : self.end])
        self.password_line = None
        self.has_encryption = False
        for raw in self.lines[self.start + 1 : self.end]:
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            line = line.removeprefix("- ").strip()
            key = line.split(":", 1)[0].strip()
            if key == "platform" and line.split(":", 1)[1].strip() == "esphome":
                continue
            if key == "password":
                self.password_line = line
            elif key in ("encryption", "key", "allow_plaintext_upload"):
                self.has_encryption = True
            elif line == "{}":
                continue
            else:
                raise Stop(
                    f"{path.name}: the ota: block has an option this script doesn't "
                    f"know ('{line}'); migrate this node by hand"
                )

    @property
    def backup(self) -> Path:
        return self.path.with_name(self.path.name + BACKUP_SUFFIX)

    def migration_block(self, with_password: bool) -> str:
        lines = ["ota:\n", "  - platform: esphome\n"]
        if with_password:
            lines.append(f"    {self.password_line}   # only answers the old firmware\n")
        lines += [
            "    encryption:\n",
            "      allow_plaintext_upload: true   # this one install only\n",
        ]
        return "".join(lines)

    def write(self, block: str) -> None:
        self.backup.write_text(self.text)
        new = "".join(self.lines[: self.start]) + block + "".join(self.lines[self.end :])
        self.path.write_text(new)

    def restore(self) -> None:
        if self.backup.exists():
            self.path.write_text(self.text)
            self.backup.unlink()


def locate_ota_file(yaml_path: Path) -> OtaBlock:
    files = config_files(yaml_path)
    for f in files:
        b = f.with_name(f.name + BACKUP_SUFFIX)
        if b.exists():
            raise Stop(
                f"{b} exists: an earlier run did not finish. Check {f.name} against "
                f"it (restore it with: mv '{b}' '{f}'), then run again"
            )
    holders = [f for f in files if find_ota_block(f.read_text().splitlines())]
    if len(holders) != 1:
        names = ", ".join(f.name for f in holders) or "none"
        raise Stop(f"expected exactly one file with an ota: block, found: {names}")
    return OtaBlock(holders[0])


# --- the device side -------------------------------------------------------


async def _device_info(ip: str, port: int, key: str | None):
    from aioesphomeapi import APIClient

    cli = APIClient(ip, port, None, noise_psk=key, client_info="ota-migrate")
    try:
        await asyncio.wait_for(cli.connect(login=True), 15)
        return await asyncio.wait_for(cli.device_info(), 10)
    finally:
        with contextlib.suppress(Exception):
            await cli.disconnect(force=True)


def device_info(ip: str, port: int, key: str | None):
    """(DeviceInfo, None) or (None, why not)."""
    try:
        return asyncio.run(_device_info(ip, port, key)), None
    except Exception as err:  # every failure is reported, none is fatal here
        return None, f"{type(err).__name__}: {err}"


AUTH_NAMES = {
    espota2.RESPONSE_AUTH_OK: "no password",
    espota2.RESPONSE_REQUEST_AUTH: "asks for the password (MD5)",
    espota2.RESPONSE_REQUEST_SHA256_AUTH: "asks for the password (SHA256)",
}


def _ota_session(ip: str, port: int, key: str | None) -> tuple[bool, int]:
    """Negotiate up to the auth answer, send no image. Returns
    (device offers encryption, auth answer byte)."""
    sock = socket.create_connection((ip, port), timeout=OTA_TIMEOUT)
    with contextlib.closing(sock):
        sock.settimeout(OTA_TIMEOUT)
        session, _, features, extended, _ = espota2._negotiate_session(sock, key)
        offers = bool(extended and features & espota2.SERVER_FEATURE_SUPPORTS_NOISE)
        (auth,) = espota2.receive_exactly(session, 1, "auth", None)
        with contextlib.suppress(OSError):
            session.close()
        return offers, auth


class OtaState:
    def __init__(self, ip: str, port: int, key: str):
        self.reachable = True
        self.offers = False
        self.plain_auth: str | None = None  # what a plaintext upload meets
        self.key: str | None = None  # accepted / rejected / None (not tried)
        self.enc_auth: str | None = None  # what an encrypted upload meets
        try:
            self.offers, auth = _ota_session(ip, port, None)
            self.plain_auth = AUTH_NAMES.get(auth, f"answer 0x{auth:02X}")
        except espota2.OTANetworkError as err:
            self.plain_auth = f"no answer ({err})"
            self.reachable = False
        except OSError as err:
            self.plain_auth = f"no answer ({err})"
            self.reachable = False
        except espota2.OTAError as err:
            # e.g. "requires an encrypted OTA connection": the offer is in the
            # features, which we saw only if negotiation got that far
            self.plain_auth = f"refused ({err})"
            self.offers = True
        if not self.reachable:
            return
        try:
            _, auth = _ota_session(ip, port, key)
            self.key = "accepted"
            self.enc_auth = AUTH_NAMES.get(auth, f"answer 0x{auth:02X}")
        except espota2.OTAEncryptionNotOffered:
            self.offers = False
        except espota2.OTAKeyRejected as err:
            self.offers = True
            self.key = f"rejected ({err})"
        except (espota2.OTAError, OSError) as err:
            self.key = f"unclear ({err})"

    @property
    def final(self) -> bool:
        return self.key == "accepted" and self.enc_auth == "no password"

    def report(self) -> None:
        say(f"  offers OTA encryption:  {'yes' if self.offers else 'no'}")
        say(f"  plaintext upload meets: {self.plain_auth}")
        if self.offers:
            say(f"  api key:                {self.key}")
            if self.enc_auth:
                say(f"  encrypted upload meets: {self.enc_auth}")


def asks_password(auth: str | None) -> bool:
    return (auth or "").startswith("asks for the password")


def version_tuple(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


# --- the walk-through ------------------------------------------------------


def check_identity(name: str, ip: str, api_port: int, key: str):
    info, err = device_info(ip, api_port, key)
    if info is None and err and err.startswith("EncryptionPlaintextAPIError"):
        # Firmware built before the api key was added: its api is plaintext,
        # which still tells us who it is
        say("  api: the running firmware's api is not encrypted yet; checking it")
        say("       without the key instead")
        info, err = device_info(ip, api_port, None)
        if info is not None:
            say("  note: after this flash the api requires the key, so Home Assistant")
            say("        will ask for it (Settings > Devices > ESPHome > Reconfigure)")
    if info is None:
        say(f"  api: could not connect with this YAML's api key ({err})")
        if not confirm_shady(
            f"{ip} did not answer the api with this YAML's key, so I can't confirm "
            f"it is '{name}'. It may be the wrong IP, offline, or running another key.",
            name,
        ):
            raise Stop("stopped before changing anything")
        return None
    say(f"  name:            {info.name}")
    say(f"  friendly name:   {info.friendly_name}")
    say(f"  MAC:             {info.mac_address}")
    say(f"  model:           {info.model}")
    say(f"  ESPHome version: {info.esphome_version} (local {LOCAL_VERSION})")
    say(f"  built:           {info.compilation_time}")
    if info.name != name:
        if not confirm_shady(
            f"{ip} says it is '{info.name}', but this YAML builds '{name}'. "
            "Flashing would replace that device's firmware with this one.",
            name,
        ):
            raise Stop("stopped before changing anything")
    if version_tuple(info.esphome_version) > version_tuple(LOCAL_VERSION):
        if not confirm_shady(
            f"the device runs ESPHome {info.esphome_version}, newer than your local "
            f"{LOCAL_VERSION}; this would downgrade it.",
            name,
        ):
            raise Stop("stopped before changing anything")
    return info


def run_esphome(*args: str) -> int:
    cmd = [sys.executable, "-m", "esphome", *args]
    say(f"$ {' '.join(cmd[2:])}")
    return subprocess.call(cmd)


def wait_for_new_build(name, ip, api_port, key, before) -> object | None:
    say(f"Waiting up to {int(COME_BACK_TIMEOUT)} s for {name} to come back...")
    deadline = time.monotonic() + COME_BACK_TIMEOUT
    last_err = None
    while time.monotonic() < deadline:
        info, last_err = device_info(ip, api_port, key)
        if info is not None and (before is None or info.compilation_time != before.compilation_time):
            return info
        time.sleep(5)
    say(f"  no new build seen ({last_err or 'it still reports the old build time'})")
    return None


def migrate(yaml_path: Path, ip: str) -> int:
    step("1. Config")
    config = load_config(yaml_path)
    name = CORE.name
    key = static_encryption_key(config.get(CONF_API) or {})
    if not key:
        raise Stop("this YAML has no api encryption key; add one before migrating OTA")
    key = str(key)
    items = espota2.esphome_ota_items(config)
    if not items:
        raise Stop("no 'ota: platform: esphome' in this config")
    ota_port = items[0][CONF_PORT]
    api_port = config[CONF_API][CONF_PORT]
    ota = locate_ota_file(yaml_path)
    say(f"  node:      {name} ({CORE.target_platform})")
    say(f"  device:    {ip} (api {api_port}, OTA {ota_port})")
    say(f"  ota block: {ota.path}")
    say("  " + ota.block.rstrip().replace("\n", "\n  "))

    step("2. Is this the right device?")
    before = check_identity(name, ip, api_port, key)

    step("3. What will its OTA accept?")
    state = OtaState(ip, ota_port, key)
    state.report()
    if not state.reachable:
        raise Stop(f"nothing answered on {ip}:{ota_port}; nothing was changed")

    if state.final:
        plan, block = "final", FINAL_BLOCK
        say("\nThe running firmware takes encrypted uploads with the api key and no")
        say("password. Plan: upload with the final block, no plaintext at any point:")
    elif state.offers and state.key and state.key.startswith("rejected"):
        raise Stop(
            "the device encrypts OTA with a different key than this YAML's api key. "
            "Find the key it runs (an older secrets.yaml?) before touching it"
        )
    elif state.offers and state.key == "accepted" and asks_password(state.enc_auth):
        if not ota.password_line:
            raise Stop("it still asks for an OTA password, but this ota: block has none")
        plan, block = "bridge", ota.migration_block(with_password=True)
        say("\nThe running firmware encrypts with the api key but still asks for the")
        say("OTA password. The upload stays encrypted; the password only answers the")
        say("old firmware and is not built into the new one. Temporary block:")
    elif not state.offers and asks_password(state.plain_auth):
        if not ota.password_line:
            raise Stop("it asks for an OTA password, but this ota: block has none")
        plan, block = "migrate", ota.migration_block(with_password=True)
        say("\nThe running firmware can't encrypt OTA (older than 2026.9 or built")
        say("without an api key). This one upload goes in plaintext, answered with")
        say("the old password; the new build encrypts from then on. Temporary block:")
    elif not state.offers and state.plain_auth == "no password":
        plan, block = "migrate", ota.migration_block(with_password=False)
        say("\nThe running firmware can't encrypt OTA and has no OTA password. This")
        say("one upload goes in plaintext; the new build encrypts from then on.")
        say("Temporary block:")
    else:
        raise Stop("the OTA answers don't fit any known case; nothing was changed")
    say("  " + block.rstrip().replace("\n", "\n  "))
    if plan == "migrate":
        say("\n  A plaintext upload carries the image (wifi password, api key) unencrypted")
        say("  over your LAN, once. That is what the device has been taking until now.")

    if not confirm(f"\nWrite this block into {ota.path.name} for now?"):
        raise Stop("stopped before changing anything")
    try:
        if block.strip() != ota.block.strip():
            ota.write(block)
        step("4. Compile")
        if run_esphome("compile", str(yaml_path)) != 0:
            raise Stop("compile failed; nothing was uploaded")
        say("\nCheck the RAM/Flash lines above. On 1 MB boards (esp01_1m) the new image")
        say("must fit next to the running one, or the upload is refused (safely).")
        if not confirm(f"Upload to {name} at {ip} now?"):
            raise Stop("stopped before uploading; the device is unchanged")

        step("5. Upload")
        if run_esphome("upload", str(yaml_path), "--device", ip) != 0:
            raise Stop(
                "the upload failed. A failed or refused OTA leaves the running "
                "firmware in place; run this again to re-check the device"
            )
    finally:
        ota.restore()
        say(f"\n({ota.path.name} restored to how it was)")

    step("6. Confirm")
    after = wait_for_new_build(name, ip, api_port, key, before)
    if after is not None:
        say(f"  {after.name} is back: ESPHome {after.esphome_version}, built {after.compilation_time}")
    state = OtaState(ip, ota_port, key)
    state.report()
    if after is not None and state.final:
        say(f"\nDone: {name} runs the new build and takes encrypted OTA with the api")
        say("key and no password. Its next upload can use 'encryption: {}'.")
        return 0
    say(f"\n{name} didn't confirm cleanly. Nothing is lost: run this again to see")
    say("what it will accept now (with safe mode, a build that fails to boot")
    say("10 times comes back with only wifi and OTA).")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("config", type=Path, help="the node's YAML file")
    parser.add_argument("--device", required=True, help="the node's IP address")
    args = parser.parse_args()
    try:
        ipaddress.ip_address(args.device)
    except ValueError:
        parser.error("--device must be an IP address")
    if not args.config.is_file():
        parser.error(f"{args.config} not found")
    import logging

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    try:
        return migrate(args.config, args.device)
    except Stop as stop:
        say(f"\nStopped: {stop}")
        return 2
    except KeyboardInterrupt:
        say("\nInterrupted.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
