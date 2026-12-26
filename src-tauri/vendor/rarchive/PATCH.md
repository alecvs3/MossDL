# Changes to rarchive 0.1.2

Source: https://crates.io/crates/rarchive/0.1.2 (MIT, commit 174563e). The command line tool is left out.

- `Entry::redirect` gives the kind and target of a RAR 5 link. Upstream only sets `is_link`.
- RAR 5 links have no content, so extraction skips them. Upstream tries to decode them, which fails.

The changes are in `src/archive.rs`, apart from the export in `src/lib.rs` and `redirect: None` in the other formats.
Drop this copy once a release does the same.
