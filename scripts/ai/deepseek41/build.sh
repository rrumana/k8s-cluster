#!/usr/bin/env bash
# Rebuild the 1214 port on an ARM64 buildx worker.
set -Eeuo pipefail
cd "$(dirname "$0")"
readarray -t pins < <(python3 -c '
import json
with open("pins.json") as handle:
    pins = json.load(handle)
for key in ("runtime_base_image", "recipe_revision", "engine_revision", "inputs_revision"):
    print(pins[key])
')
docker buildx build --platform linux/arm64 --progress plain \
  --build-arg "BASE_IMAGE=${pins[0]}" --build-arg "RECIPE_REV=${pins[1]}" \
  --build-arg "ENGINE_REV=${pins[2]}" --build-arg "INPUTS_REV=${pins[3]}" \
  --tag "${1:?Supply a new Harbor tag for the rebuilt runtime}" --push .
