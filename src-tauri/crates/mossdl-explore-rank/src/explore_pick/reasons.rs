//! Short reasons a person can check, taken from the same clues the trees read.

/// Reason codes for one `file_rows` row, most useful first. The page turns them into words.
pub fn explain(row: &[f64]) -> Vec<&'static str> {
    const FILE: usize = super::clues::MATCH_COLUMNS * 2;
    let yes = |c: usize| row[c] > 0.5;
    [
        (yes(FILE + 2), "version_match"),
        (yes(5), "version_other"),
        (yes(7), "system_match"),
        (yes(8), "system_other"),
        (yes(9), "chip_match"),
        (yes(10), "chip_other"),
        (yes(11), "form_match"),
        (yes(12), "form_other"),
        (row[FILE] > 0.9, "newest_version"),
        (yes(6) || yes(FILE + 1), "older_version"),
        (yes(FILE + 3), "test_version"),
        (yes(14), "excluded_word"),
        (yes(1) && row[0] > 0.5, "name_match"),
        (yes(FILE + 13), "same_site"),
    ]
    .into_iter()
    .filter_map(|(hit, code)| hit.then_some(code))
    .collect()
}
