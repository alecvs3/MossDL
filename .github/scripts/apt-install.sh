#!/usr/bin/env bash
# Installs Linux packages. A mirror that hangs costs two minutes and a retry, not the whole job.
set -euo pipefail
fetch=(sudo timeout -k 10 120 apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=20)
for try in 1 2 3; do
  # Only the downloads are cut short; stopping the install itself would leave dpkg half done.
  if "${fetch[@]}" update && "${fetch[@]}" install -y --download-only "$@"; then break; fi
  echo "::warning::apt download attempt $try failed or hung"
done
sudo apt-get install -y "$@"
