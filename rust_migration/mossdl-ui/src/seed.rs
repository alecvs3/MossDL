//! Deterministic sample queue seeder for Manual Checkpoint M1 & headless tests.

use mossdl_ui_model::downloads::DownloadItem;
use mossdl_ui_model::shell::AppUiModel;

pub fn demo_model(fresh_profile: bool) -> AppUiModel {
    let mut model = AppUiModel::default();
    if fresh_profile {
        model.wizard_visible = true;
        return model;
    }

    let mut items = vec![
        DownloadItem {
            id: "demo-1".into(),
            name: "MossDL-0.6.0-preview-x64.iso".into(),
            url: "https://cdn.example.test/releases/MossDL-0.6.0-preview-x64.iso".into(),
            destination: "/downloads/MossDL-0.6.0-preview-x64.iso".into(),
            state: "downloading".into(),
            size: 1_250_000_000,
            completed_bytes: 540_000_000,
            speed_bps: 48_500_000.0,
            revision: 3,
            stage: Some("downloading".into()),
            error: None,
            package_key: None,
            package_part_number: None,
            package_part_count: None,
            package_name: None,
            ..Default::default()
        },
        DownloadItem {
            id: "demo-2".into(),
            name: "Design-System-Assets.7z".into(),
            url: "https://files.example.test/Design-System-Assets.7z".into(),
            destination: "/downloads/Design-System-Assets.7z".into(),
            state: "paused".into(),
            size: 420_000_000,
            completed_bytes: 168_000_000,
            speed_bps: 0.0,
            revision: 2,
            stage: Some("paused".into()),
            error: None,
            package_key: None,
            package_part_number: None,
            package_part_count: None,
            package_name: None,
            ..Default::default()
        },
        DownloadItem {
            id: "demo-3".into(),
            name: "Mirror-Unavailable-Sample.bin".into(),
            url: "https://mirror.example.test/Mirror-Unavailable-Sample.bin".into(),
            destination: "/downloads/Mirror-Unavailable-Sample.bin".into(),
            state: "failed".into(),
            size: 80_000_000,
            completed_bytes: 12_000_000,
            speed_bps: 0.0,
            revision: 2,
            stage: Some("failed".into()),
            error: Some("HTTP 503 Service Unavailable".into()),
            package_key: None,
            package_part_number: None,
            package_part_count: None,
            package_name: None,
            ..Default::default()
        },
        DownloadItem {
            id: "demo-4".into(),
            name: "Release-Notes-v0.6.0.pdf".into(),
            url: "https://docs.example.test/Release-Notes-v0.6.0.pdf".into(),
            destination: "/downloads/Release-Notes-v0.6.0.pdf".into(),
            state: "completed".into(),
            size: 4_500_000,
            completed_bytes: 4_500_000,
            speed_bps: 0.0,
            revision: 4,
            stage: Some("completed".into()),
            error: None,
            package_key: None,
            package_part_number: None,
            package_part_count: None,
            package_name: None,
            ..Default::default()
        },
    ];

    for p in 1..=3 {
        items.push(DownloadItem {
            id: format!("pkg-{p}"),
            name: format!("ArchiveCollection.part{p}.rar"),
            url: format!("https://files.example.test/ArchiveCollection.part{p}.rar"),
            destination: format!("/downloads/ArchiveCollection.part{p}.rar"),
            state: "downloading".into(),
            size: 250_000_000,
            completed_bytes: (p as u64) * 65_000_000,
            speed_bps: 14_200_000.0,
            revision: 2,
            stage: Some("downloading".into()),
            error: None,
            package_key: Some("pkg:archivecollection".into()),
            package_part_number: Some(p),
            package_part_count: Some(3),
            package_name: None,
            ..Default::default()
        });
    }

    model.set_downloads(items);
    model.toggle_package_expanded("pkg:archivecollection");
    model.sidebar_badges.insert("captchas".into(), 1);
    model
}

/// Snapshot sections for `--demo`, in the engine's own shape, so pages draw samples and real data
/// with the same code.
pub fn demo_sections() -> std::collections::HashMap<String, serde_json::Value> {
    [
        ("routes", include_str!("samples/routes.json")),
        ("explore", include_str!("samples/explore.json")),
        ("captchas", include_str!("samples/captchas.json")),
        ("history", include_str!("samples/history.json")),
    ]
    .into_iter()
    .map(|(name, text)| (name.to_string(), serde_json::from_str(text).expect("sample data is valid JSON")))
    .collect()
}
