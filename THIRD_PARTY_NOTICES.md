# Third-party notices

MossDL is licensed under GPL-3.0-or-later. It ships with the direct dependencies
below, each under its own licence (their dependencies are listed in `Cargo.lock`
and `package-lock.json`).

Not shipped: the user's own 7-Zip, if installed, is used for a few old RAR formats;
the solver browsers Clearcote (BSD-3-Clause) and Camoufox (MPL-2.0), Node.js (MIT) and
FFmpeg are downloaded on request from their own releases; ad-block
filter lists are downloaded from their publishers and keep their own licences.

## Rust (transfer core, archive worker, desktop shell)

| Name | Version | Licence |
|---|---|---|
| adblock | 0.13.3 | MPL-2.0 |
| aes | 0.8.4 | MIT OR Apache-2.0 |
| base64 | 0.22.1 | MIT OR Apache-2.0 |
| boringtun | 0.7.1 | BSD-3-Clause |
| bzip2 | 0.6.1 | MIT OR Apache-2.0 |
| cbc | 0.1.2 | MIT OR Apache-2.0 |
| crc32fast | 1.5.0 | MIT OR Apache-2.0 |
| ctr | 0.9.2 | MIT OR Apache-2.0 |
| flate2 | 1.1.10 | MIT OR Apache-2.0 |
| fs2 | 0.4.3 | MIT/Apache-2.0 |
| futures-util | 0.3.32 | MIT OR Apache-2.0 |
| getrandom | 0.3.4 | MIT OR Apache-2.0 |
| lzma-rust2 | 0.25.0 | Apache-2.0 |
| md-5 | 0.10.6 | MIT OR Apache-2.0 |
| mimalloc | 0.1.52 | MIT |
| oem_cp | 2.1.2 | MIT |
| rarchive | 0.1.2 | MIT |
| regex | 1.12.4 | MIT OR Apache-2.0 |
| reqwest | 0.13.2 | MIT OR Apache-2.0 |
| rfd | 0.15.4 | MIT |
| rusqlite | 0.41.1 | MIT |
| rust-par2 | 0.2.0 | MIT OR Apache-2.0 |
| scraper | 0.22.0 | ISC |
| serde | 1.0.228 | MIT OR Apache-2.0 |
| serde_json | 1.0.157 | MIT OR Apache-2.0 |
| sevenz-rust2 | 0.24.2 | Apache-2.0 |
| sha1 | 0.10.7 | MIT OR Apache-2.0 |
| sha2 | 0.10.9 | MIT OR Apache-2.0 |
| smoltcp | 0.14.0 | 0BSD |
| socket2 | 0.5.10 | MIT OR Apache-2.0 |
| tar | 0.4.46 | MIT OR Apache-2.0 |
| tauri | 2.13.1 | Apache-2.0 OR MIT |
| tauri-plugin-updater | 2.14.1 | Apache-2.0 OR MIT |
| tokio | 1.54.2 | MIT |
| url | 2.5.9 | MIT OR Apache-2.0 |
| windows-sys | 0.61.2 | MIT OR Apache-2.0 |
| zip | 9.10.0 | MIT |
| zstd | 0.14.5 | BSD-3-Clause |

## Interface

| Name | Version | Licence |
|---|---|---|
| @tauri-apps/api | 2.13.0 | Apache-2.0 OR MIT |
| i18next | 27.2.12 | MIT |
| react | 19.2.8 | MIT |
| react-dom | 19.2.8 | MIT |
| react-i18next | 18.0.3 | MIT |

## Python engine

| Name | Version | Licence |
|---|---|---|
| Pillow | 12.1.0 | MIT-CMU |
| PyCryptodome | 3.23.0 | BSD, Public Domain |
| PySocks | 1.7.1 | BSD |
| curl_cffi | 0.14.0 | MIT License |
| feedparser | 6.0.14 | BSD-2-Clause |
| gallery-dl | 1.32.22 | GPL-2.0-only |
| httpx | 0.28.1 | BSD-3-Clause |
| keyring | 25.7.0 | MIT |
| mutagen | 1.48.1 | GPL-2.0-or-later |
| packaging | 25.0 | Apache Software License, BSD License |
| patchright | 1.62.3 | Apache-2.0 |
| playwright | 1.57.0 | Apache-2.0 |
| yt-dlp | 2026.12.06 | Unlicense |
| yt-dlp-ejs | 0.9.0 | Unlicense AND MIT AND ISC |
