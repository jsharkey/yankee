#!/usr/bin/env python3
"""Check, without uploading anything, whether ESPHome nodes will take an
encrypted OTA upload with their api encryption key.

Run it in the same venv as `esphome` (2026.11 or newer), from the directory
that holds the YAML files and secrets.yaml:

    cd mahog && python3 ../misc/ota_preflight.py dim-*.yaml mitsu-*.yaml \
        emporia.yaml garage.yaml nest.yaml projector.yaml stoplights.yaml theatre.yaml

For each node it reads the config (as `esphome config` would), then opens the
OTA port and tries a Noise handshake with the api key. No firmware is sent and
the device is not rebooted.

Results:
  ACCEPTED     the running firmware encrypts OTA with this key: switching the
               YAML to `ota: encryption: {}` and uploading over the air works.
  NOT OFFERED  the running firmware can't encrypt OTA (older than 2026.9, or
               built without an api key): do the one-time migration install
               (`allow_plaintext_upload: true`, plus the old password).
  REJECTED     the device encrypts, but with a different key than this YAML's
               api key: find the key it runs before touching it.
  UNREACHABLE  no answer: offline, wrong address, or OTA on another port.
  DEVICE ERROR it answered, but not about the key (busy, mid-reboot): retry.
"""

import argparse
import logging
from pathlib import Path
import sys

from esphome import espota2
from esphome.components.noise import static_encryption_key
from esphome.config import read_config
from esphome.const import CONF_API, CONF_PORT
from esphome.core import CORE


def check(path: Path, timeout: float) -> tuple[str, str]:
    CORE.reset()
    CORE.config_path = path.resolve()
    config = read_config({}, skip_external_update=True)
    if config is None:
        return "CONFIG ERROR", "esphome could not read this config"
    CORE.config = config
    host = CORE.address
    key = static_encryption_key(config.get(CONF_API) or {})
    if not key:
        return "NO API KEY", f"{host}: this YAML has no api encryption key to try"
    items = espota2.esphome_ota_items(config)
    if not items:
        return "NO OTA", f"{host}: no 'ota: platform: esphome' in this YAML"
    port = items[0][CONF_PORT]
    result = espota2.probe_ota_key(
        host, port, str(key), timeout=timeout, retry_rejected=False
    )
    return result.value.upper(), f"{host}:{port}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("configs", nargs="+", type=Path)
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.ERROR,
        format="%(levelname)s %(message)s",
    )

    rows = []
    for path in args.configs:
        try:
            status, detail = check(path, args.timeout)
        except Exception as err:  # keep going through the rest of the list
            status, detail = "ERROR", str(err)
        rows.append((path.name, status, detail))
        print(f"{path.name:<22} {status:<13} {detail}", flush=True)

    ok = sum(1 for _, s, _ in rows if s == "ACCEPTED")
    print(f"\n{ok}/{len(rows)} ready for 'ota: encryption: {{}}'")
    return 0 if ok == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
