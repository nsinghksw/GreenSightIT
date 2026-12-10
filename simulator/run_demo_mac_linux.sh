#!/bin/sh
# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
# GreenSight IT - TEST with simulated data: server + dashboard + simulator + an agent on this computer
# Usage: sh simulator/run_demo_mac_linux.sh [--share] [--no-agent] [--port=N]
# Installs what is missing (uv, Python 3.12, packages) the first time. Works from any folder.
HERE="$(cd "$(dirname "$0")" && pwd)"
for s in "$HERE/../setup/setup_and_run.sh" "$HERE/../../setup/setup_and_run.sh" "$PWD/setup/setup_and_run.sh"; do
  [ -f "$s" ] && exec sh "$s" --mode=demo "$@"
done
echo "Could not find setup/setup_and_run.sh. Run this from inside the GreenSight IT project folder."; exit 1
