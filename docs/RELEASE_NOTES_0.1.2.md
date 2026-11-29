# MossDL v0.1.2

## Installer

- Installed builds now find their bundled providers and run provider workers. In v0.1.1 some installed downloads could fail because the provider files or worker could not be located.
- Removed seven provider entries whose implementations were missing.

## Download engine

- The first request now carries file data, so downloads start without a separate probe.
- Disk writes are batched and checkpoint flushing runs off the write path, with bounded memory use.
- Better recovery from dropped connections and server errors, learned per-host connection limits, and replacement of unusually slow connections.
- Faster queueing and lower engine overhead for batches of small files.
- Pause and cancel reach stalled connections sooner.
- An adaptive range planner is included but observes only by default (`TRANSFER_RANGE_PLANNER=adaptive` turns it on).

## Interface

- Refined column layout and welcome wizard, with direct links to MossDL Capture for [Chrome](https://chromewebstore.google.com/detail/mossdl-capture/dknlgnaknfaoflbmobdknjfjdagieccm) and [Firefox](https://addons.mozilla.org/firefox/addon/mossdl-capture/).

## Benchmarks

Results for nine clients, with per-round data, are at [mossdl.com/compare](https://mossdl.com/compare/). They are loopback tests on one PC; live results will differ.

## Signing

Installers are signed for in-app update verification. Windows Authenticode signing is not configured yet, so SmartScreen may show a warning.
