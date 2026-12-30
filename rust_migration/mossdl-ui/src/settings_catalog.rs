//! What each settings tab shows, in order. Keys, types and ranges come from
//! `engine/settings_schema.json`; this file adds the words and the offered choices.

#[derive(Clone, Copy)]
pub enum Control {
    Toggle,
    /// A list of (saved value, shown label).
    Choice(&'static [(&'static str, &'static str)]),
    /// Numbers offered in a list, with the unit shown after each.
    Pick(&'static [i64], &'static str),
    /// A number typed into a box, with its unit.
    Number(&'static str),
    /// Text typed into a box; the placeholder shows what empty means.
    Text(&'static str),
    /// A folder: typed, or picked with a button.
    Folder(&'static str),
    /// The proxy switch and address, which save together.
    Proxy,
}

#[derive(Clone, Copy)]
pub struct Row {
    pub section: &'static str,
    pub key: &'static str,
    /// Like the title and the text below, a key for [`words`].
    pub group: &'static str,
    pub title: &'static str,
    pub about: &'static str,
    pub control: Control,
}

/// (id, words, icon)
pub const TABS: &[(&str, &str, &str)] = {
    use crate::icons::ic;
    &[
        ("general", "settings.tabs.general", ic::SETTINGS),
        ("media", "settings.tabs.media", ic::PLAY),
        ("network", "settings.tabs.network", ic::NETWORK),
        ("appearance", "settings.tabs.appearance", ic::EYE),
        ("notifications", "settings.tabs.notifications", ic::BELL),
        ("captcha", "settings.tabs.captcha", ic::SHIELD),
        ("shortcuts", "settings.tabs.shortcuts", ic::TERMINAL),
        ("routes", "routes.title", ic::WIFI),
        ("accounts", "settings.tabs.accounts", ic::USER_CHECK),
        ("plugins", "settings.tabs.plugins", ic::LAYERS),
    ]
};

/// The text for a key. Names that are the same in every language stand here as they are.
pub fn words(key: &'static str) -> &'static str {
    crate::i18n::find(key).map_or(key, |text| &**text)
}

pub fn tab_label(id: &str) -> &'static str {
    TABS.iter().find(|tab| tab.0 == id).map_or_else(|| words("settings.title"), |tab| words(tab.1))
}

const fn row(section: &'static str, key: &'static str, group: &'static str, title: &'static str, about: &'static str, control: Control) -> Row {
    Row { section, key, group, title, about, control }
}

use Control::{Choice, Folder, Number, Pick, Proxy, Text, Toggle};

pub const UNPACK: &[(&str, &str)] = &[("auto", "common.auto"), ("always", "native.always"), ("never", "native.never")];
pub const HOST_CONTROL: &[(&str, &str)] = &[("python", "Python"), ("shadow", "settingsExt.hostControlShadow"), ("rust", "Rust")];
pub const MODES: &[(&str, &str)] = &[("video_audio", "settingsExt.mediaModeVideoAudio"), ("audio_only", "settingsExt.mediaModeAudioOnly"), ("video_only", "settingsExt.mediaModeVideoOnly")];
pub const RESOLUTIONS: &[(&str, &str)] = &[
    ("best", "settingsExt.mediaResBest"), ("2160", "2160p (4K)"), ("1440", "1440p (2K)"), ("1080", "settingsExt.mediaRes1080"),
    ("720", "settingsExt.mediaRes720"), ("480", "480p"), ("360", "360p"),
];
pub const CONTAINERS: &[(&str, &str)] = &[("auto", "settingsExt.mediaContainerAuto"), ("mp4", "settingsExt.mediaContainerMp4"), ("mkv", "settingsExt.mediaContainerMkv"), ("webm", "WebM")];
pub const AUDIO_FORMATS: &[(&str, &str)] = &[("best", "settingsExt.mediaAudioBest"), ("mp3", "MP3"), ("m4a", "M4A (AAC)"), ("flac", "settingsExt.mediaAudioFlac"), ("opus", "Opus")];
pub const BITRATES: &[(&str, &str)] = &[("320", "320 kbps"), ("192", "192 kbps"), ("128", "128 kbps")];
pub const SUBTITLES: &[(&str, &str)] = &[("off", "common.off"), ("embed", "settingsExt.mediaSubtitlesEmbed"), ("sidecar", "settingsExt.mediaSubtitlesSidecar")];
pub const PLAYLISTS: &[(&str, &str)] = &[("single", "settingsExt.mediaPlaylistSingle"), ("all", "settingsExt.mediaPlaylistAll")];
pub const BROWSERS: &[(&str, &str)] = &[("", "settingsExt.mediaCookiesNone"), ("chrome", "Google Chrome"), ("edge", "Microsoft Edge"), ("firefox", "Mozilla Firefox"), ("brave", "Brave")];
pub const ROW_SIZES: &[(&str, &str)] = &[("small", "settingsExt.rowSize_small"), ("medium", "settingsExt.rowSize_medium"), ("large", "settingsExt.rowSize_large")];
pub const SCALES: &[(&str, &str)] = &[("Auto", "common.auto"), ("100%", "100%"), ("110%", "110%"), ("125%", "125%"), ("150%", "150%")];
pub const COLOR_MODES: &[(&str, &str)] = &[("dark", "settings.colorModes.dark"), ("light", "settings.colorModes.light"), ("system", "settings.colorModes.system")];
pub const FONTS: &[(&str, &str)] = &[("Inter", "Inter"), ("Segoe UI", "Segoe UI"), ("Roboto", "Roboto"), ("JetBrains Mono", "JetBrains Mono"), ("system-ui", "settingsExt.fontSystemDefault")];
pub const SOUNDS: &[(&str, &str)] = &[("windows_notify", "settings.soundPresets.windows_notify"), ("chime", "settings.soundPresets.chime"), ("ding", "settings.soundPresets.ding")];
pub const LANGUAGES: &[(&str, &str)] = &[
    ("auto", "language.autoOption"), ("en", "English"), ("zh-Hans", "简体中文"), ("zh-Hant", "繁體中文"), ("es", "Español"),
    ("de", "Deutsch"), ("fr", "Français"), ("pt-BR", "Português (Brasil)"), ("ru", "Русский"), ("ja", "日本語"),
    ("ko", "한국어"), ("it", "Italiano"), ("pl", "Polski"), ("tr", "Türkçe"), ("nl", "Nederlands"), ("uk", "Українська"),
    ("vi", "Tiếng Việt"), ("id", "Bahasa Indonesia"), ("th", "ไทย"), ("cs", "Čeština"), ("sv", "Svenska"),
    ("fi", "Suomi"), ("el", "Ελληνικά"), ("ar", "العربية"), ("he", "עברית"), ("fa", "فارسی"), ("hi", "हिन्दी"),
];

pub const ROWS: &[Row] = &[
    row("general", "startWithWindows", "settingsExt.sectionStartup", "settingsExt.launchOnStartup", "settingsExt.launchOnStartupSub", Toggle),
    row("general", "systemTray", "settingsExt.sectionStartup", "settingsExt.minimizeToTray", "settingsExt.minimizeToTraySub", Toggle),
    row("general", "autoStart", "settingsExt.sectionStartup", "settingsExt.resumeOnLaunch", "settingsExt.resumeOnLaunchSub", Toggle),
    row("general", "clipboardWatcher", "settingsExt.sectionStartup", "settingsExt.clipboardWatcher", "settingsExt.clipboardWatcherSub", Toggle),
    row("general", "clickNLoad", "settingsExt.sectionStartup", "settingsExt.clickNLoad", "settingsExt.cnlSub", Toggle),
    row("general", "savePath", "settings.sections.storage", "settingsExt.defaultSaveLocation", "settingsExt.defaultSaveLocationSub", Folder("settings.tabs.downloads")),
    row("general", "clearOnExit", "settings.sections.storage", "settingsExt.clearHistoryOnExit", "settingsExt.clearHistoryOnExitSub", Toggle),
    row("general", "clearOnStartup", "settings.sections.storage", "settingsExt.clearDownloadsOnStartup", "settingsExt.clearDownloadsOnStartupSub", Toggle),
    row("general", "confirmClear", "settings.sections.storage", "settingsExt.confirmBeforeClearing", "settingsExt.confirmBeforeClearingSub", Toggle),
    row("general", "maxConcurrent", "settings.tabs.downloads", "settingsExt.maxConcurrent", "settingsExt.maxConcurrentSub", Pick(&[1, 2, 3, 4, 5, 8, 10], "")),
    row("general", "retryFailed", "settings.tabs.downloads", "settingsExt.retryFailed", "settingsExt.retryFailedSub", Toggle),
    row("general", "retryCount", "settings.tabs.downloads", "settingsExt.retryAttempts", "settingsExt.retryAttemptsSub", Pick(&[1, 2, 3, 5, 10], "")),
    row("general", "autoExtractArchives", "native.kindArchives", "settingsExt.autoExtractArchives", "settingsExt.autoExtractArchivesSub", Toggle),
    row("general", "extractPath", "native.kindArchives", "native.extractTo", "native.extractToSub", Folder("native.sameFolder")),
    row("general", "directUnpackMode", "native.kindArchives", "native.directUnpack", "native.directUnpackSub", Choice(UNPACK)),
    row("general", "packageSubfolder", "native.kindArchives", "settingsExt.packageSubfolder", "settingsExt.packageSubfolderSub", Toggle),
    row("general", "deleteArchivesAfterExtract", "native.kindArchives", "settingsExt.deleteArchivesAfterExtract", "settingsExt.deleteArchivesAfterExtractSub", Toggle),
    row("general", "autoTrySitePasswords", "native.kindArchives", "native.tryPasswords", "native.tryPasswordsSub", Toggle),
    row("general", "hostControl", "native.kindArchives", "settingsExt.hostCooldownDecisions", "settingsExt.hostCooldownDecisionsSub", Choice(HOST_CONTROL)),
    row("media", "mediaMode", "settingsExt.mediaSectionFormat", "settingsExt.mediaDefaultMode", "settingsExt.mediaDefaultModeSub", Choice(MODES)),
    row("media", "mediaMaxResolution", "settingsExt.mediaSectionFormat", "settingsExt.mediaMaxRes", "settingsExt.mediaMaxResSub", Choice(RESOLUTIONS)),
    row("media", "mediaContainer", "settingsExt.mediaSectionFormat", "settingsExt.mediaContainer", "settingsExt.mediaContainerSub", Choice(CONTAINERS)),
    row("media", "mediaAudioFormat", "settingsExt.mediaSectionFormat", "settingsExt.mediaAudioFormat", "settingsExt.mediaAudioFormatSub", Choice(AUDIO_FORMATS)),
    row("media", "mediaAudioBitrate", "settingsExt.mediaSectionFormat", "settingsExt.mediaAudioBitrate", "settingsExt.mediaAudioBitrateSub", Choice(BITRATES)),
    row("media", "mediaSubtitles", "settingsExt.mediaSectionPackaging", "settingsExt.mediaSubtitles", "settingsExt.mediaSubtitlesSub", Choice(SUBTITLES)),
    row("media", "mediaSubtitleLang", "settingsExt.mediaSectionPackaging", "settingsExt.mediaSubtitleLangs", "settingsExt.mediaSubtitleLangsSub", Text("en")),
    row("media", "mediaEmbedMetadata", "settingsExt.mediaSectionPackaging", "settingsExt.mediaEmbedMeta", "settingsExt.mediaEmbedMetaSub", Toggle),
    row("media", "mediaSkipSponsors", "settingsExt.mediaSectionPackaging", "settingsExt.mediaSkipSponsors", "settingsExt.mediaSkipSponsorsSub", Toggle),
    row("media", "mediaPlaylist", "settingsExt.mediaSectionPackaging", "settingsExt.mediaPlaylist", "settingsExt.mediaPlaylistSub", Choice(PLAYLISTS)),
    row("media", "mediaFfmpegPath", "settingsExt.mediaSectionTools", "FFmpeg", "settingsExt.mediaFfmpegPathPlaceholder", Text("settingsExt.mediaFfmpegPathPlaceholder")),
    row("media", "mediaCookiesBrowser", "settingsExt.mediaSectionTools", "settingsExt.mediaCookiesBrowser", "settingsExt.mediaCookiesBrowserSub", Choice(BROWSERS)),
    row("network", "speedLimit", "downloads.columns.speed", "settingsExt.limitDownloadSpeed", "settingsExt.limitDownloadSpeedSub", Toggle),
    row("network", "speedLimitVal", "downloads.columns.speed", "settingsExt.speedCap", "settingsExt.speedCapSub", Number("MB/s")),
    row("network", "proxy", "settingsExt.sectionProxy", "settingsExt.useProxyServer", "settingsExt.useProxyServerSub", Proxy),
    row("network", "proxyAddr", "settingsExt.sectionProxy", "settingsExt.proxyAddress", "settingsExt.proxyAddressSub", Text("127.0.0.1:8080")),
    row("network", "connectionsPerFile", "routes.title", "settingsExt.connectionsPerFile", "settingsExt.connectionsPerFileSub", Pick(&[1, 2, 4, 8, 16, 32], "")),
    row("network", "timeoutSeconds", "routes.title", "settingsExt.timeout", "settingsExt.timeoutSub", Pick(&[10, 30, 60, 120], "s")),
    row("network", "adblock", "settingsExt.adblockSection", "settingsExt.adblockEnable", "settingsExt.adblockEnableSub", Toggle),
    row("network", "adblockFullLists", "settingsExt.adblockSection", "settingsExt.adblockFullLists", "settingsExt.adblockFullListsSub", Toggle),
    row("appearance", "acrylic", "settingsExt.sectionWindow", "settingsExt.frostedGlassWindow", "settingsExt.frostedGlassWindowSub", Toggle),
    row("appearance", "rowSize", "settingsExt.sectionWindow", "settingsExt.rowSize", "settingsExt.rowSizeSub", Choice(ROW_SIZES)),
    row("appearance", "showSpeeds", "settingsExt.sectionWindow", "settingsExt.showSpeedIndicators", "settingsExt.showSpeedIndicatorsSub", Toggle),
    row("appearance", "colorMode", "settings.sections.color", "settings.rows.colorMode", "", Choice(COLOR_MODES)),
    row("appearance", "uiScale", "settingsExt.sectionDisplayScaling", "settings.sections.layout", "settingsExt.interfaceScaleSub", Choice(SCALES)),
    row("appearance", "autoFullscreenScale", "settingsExt.sectionDisplayScaling", "settingsExt.autoEnlargeFullscreen", "settingsExt.autoEnlargeFullscreenSub", Toggle),
    row("appearance", "fontFamily", "settings.sections.typography", "settings.rows.interfaceFont", "settings.rows.interfaceFontSub", Choice(FONTS)),
    row("appearance", "language", "settings.sections.language", "settings.rows.displayLanguage", "settings.rows.displayLanguageSub", Choice(LANGUAGES)),
    row("notifications", "notifComplete", "settings.sections.alerts", "settings.rows.notifComplete", "settings.rows.notifCompleteSub", Toggle),
    row("notifications", "notifFailed", "settings.sections.alerts", "settings.rows.notifFailed", "settings.rows.notifFailedSub", Toggle),
    row("notifications", "notifPause", "settings.sections.alerts", "settings.rows.notifPause", "settings.rows.notifPauseSub", Toggle),
    row("notifications", "notifSound", "settings.sections.sound", "settings.rows.notifSound", "settings.rows.notifSoundSub", Toggle),
    row("notifications", "soundPreset", "settings.sections.sound", "settings.rows.soundPreset", "", Choice(SOUNDS)),
    row("captcha", "captchaAcknowledged", "settingsExt.sectionSolverEngine", "settingsExt.captchaAcknowledge", "settingsExt.captchaTosTitle", Toggle),
    row("captcha", "captchaMaster", "settingsExt.sectionSolverEngine", "settingsExt.captchaMaster", "settingsExt.captchaMasterSub", Toggle),
    row("captcha", "captchaAudio", "settingsExt.sectionBuiltInSolvers", "settingsExt.captchaAudio", "settingsExt.captchaAudioSub", Toggle),
    row("captcha", "captchaHcaptcha", "settingsExt.sectionBuiltInSolvers", "settingsExt.captchaHcaptcha", "settingsExt.captchaHcaptchaSub", Toggle),
    row("captcha", "captchaRecaptcha", "settingsExt.sectionBuiltInSolvers", "settingsExt.captchaRecaptcha", "settingsExt.captchaRecaptchaSub", Toggle),
    row("captcha", "captchaPositional", "settingsExt.sectionBuiltInSolvers", "settingsExt.captchaPositional", "settingsExt.captchaPositionalSub", Toggle),
    row("captcha", "captchaAutoSkip", "settingsExt.sectionBuiltInSolvers", "settingsExt.captchaAutoSkip", "settingsExt.captchaAutoSkipSub", Toggle),
    row("captcha", "captchaAutoSkipSecs", "settingsExt.sectionBuiltInSolvers", "native.skipAfter", "", Number("s")),
    row("captcha", "captchaSound", "settingsExt.sectionBuiltInSolvers", "settingsExt.captchaSound", "settingsExt.captchaSoundSub", Toggle),
    row("captcha", "captcha2captcha", "settingsExt.sectionExternalSolvers", "settingsExt.captcha2captcha", "settingsExt.captcha2captchaSub", Toggle),
    row("captcha", "captchaFlare", "settingsExt.sectionExternalSolvers", "FlareSolverr", "settingsExt.captchaFlareSub", Toggle),
    row("captcha", "captchaFlareEndpoint", "settingsExt.sectionExternalSolvers", "settingsExt.captchaFlareEndpoint", "", Text("http://127.0.0.1:8191")),
    row("captcha", "captchaAutoSolve", "nav.captchas", "settingsExt.captchaAutoSolve", "settingsExt.captchaAutoSolveSub", Toggle),
    row("captcha", "captchaAutoSolveExplore", "nav.captchas", "exploreCaptcha.label", "exploreCaptcha.description", Toggle),
    row("captcha", "captchaAutoOpenManual", "nav.captchas", "settingsExt.captchaAutoOpenTurnstile", "settingsExt.captchaAutoOpenTurnstileSub", Toggle),
    row("routes", "autoSwitchOnQuota", "routesExt.automaticSwitching", "routesExt.autoSwitchQuotaLabel", "routesExt.autoSwitchQuotaDesc", Toggle),
    row("routes", "switchIncludesProxies", "routesExt.automaticSwitching", "routesExt.includeProxiesWhenSwitching", "", Toggle),
    row("routes", "allowDirectFallback", "routesExt.automaticSwitching", "routesExt.allowDirectFallbackLabel", "routesExt.allowDirectFallbackDesc", Toggle),
];

/// Rows of one tab, in the order shown.
pub fn rows_of(section: &str) -> impl Iterator<Item = &'static Row> + '_ {
    ROWS.iter().filter(move |row| row.section == section)
}

/// Rows whose words or key contain `query`, for the search box.
pub fn search(query: &str) -> Vec<&'static Row> {
    let query = query.trim().to_lowercase();
    if query.is_empty() {
        return Vec::new();
    }
    ROWS.iter()
        .filter(|row| {
            [words(row.title), words(row.about), row.key, row.section, tab_label(row.section)].iter().any(|text| text.to_lowercase().contains(&query))
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::{Control, ROWS};
    use crate::theme::NAMED_THEMES;
    use mossdl_ui_model::settings::{SettingType, SettingsSchema};
    use serde_json::json;

    const MEDIA_TOOLS: &str = include_str!("../../../engine/media_tools.py");
    const NOTIFICATIONS: &str = include_str!("../../../engine/notifications.py");
    const REACT_SETTINGS: &str = include_str!("../../../src/figma/pages/SettingsPage.tsx");

    /// The names in a `_VALID_… = frozenset({…})` line of the engine.
    fn engine_set(name: &str) -> Vec<String> {
        let line = MEDIA_TOOLS.lines().find(|line| line.starts_with(name)).unwrap_or_else(|| panic!("{name} is gone"));
        let inside = &line[line.find('{').unwrap() + 1..line.find('}').unwrap()];
        inside.split(',').map(|part| part.trim().trim_matches('"').to_string()).collect()
    }

    #[test]
    fn every_key_here_has_a_text() {
        let mut keys: Vec<&str> = super::TABS.iter().map(|tab| tab.1).collect();
        for row in ROWS {
            keys.extend([row.group, row.title, row.about]);
            match row.control {
                Control::Choice(choices) => keys.extend(choices.iter().map(|choice| choice.1)),
                Control::Text(empty) | Control::Folder(empty) => keys.push(empty),
                _ => {}
            }
        }
        // A key looks like `settings.title`; names and examples such as `127.0.0.1:8080` do not.
        let is_key = |text: &str| text.split_once('.').is_some_and(|(section, _)| section.len() > 2 && section.chars().all(|c| c.is_ascii_alphabetic()));
        for key in keys.into_iter().filter(|text| is_key(text)) {
            assert!(crate::i18n::find(key).is_some(), "{key}");
        }
    }

    #[test]
    fn every_offered_choice_is_allowed() {
        let schema = SettingsSchema::global();
        for row in ROWS {
            let spec = schema.get(row.section, row.key).unwrap_or_else(|| panic!("{}.{} is not a setting", row.section, row.key));
            match row.control {
                Control::Toggle | Control::Proxy => assert_eq!(spec.setting_type, SettingType::Boolean, "{}", row.key),
                Control::Text(_) | Control::Folder(_) => assert_eq!(spec.setting_type, SettingType::String, "{}", row.key),
                Control::Number(_) => assert_eq!(spec.setting_type, SettingType::Number, "{}", row.key),
                Control::Pick(values, _) => {
                    for value in values {
                        schema.validate(row.section, row.key, &json!(value)).unwrap();
                    }
                }
                Control::Choice(choices) => {
                    for (value, _) in choices {
                        schema.validate(row.section, row.key, &json!(value)).unwrap();
                    }
                    let offered: Vec<&str> = choices.iter().map(|c| c.0).collect();
                    if let Some(allowed) = &spec.enum_values {
                        assert_eq!(offered, allowed.iter().map(String::as_str).collect::<Vec<_>>(), "{}", row.key);
                    }
                }
            }
        }
    }

    #[test]
    fn choices_without_a_schema_list_match_what_the_engine_reads() {
        for (key, set) in [
            ("mediaMode", "_VALID_MODES"),
            ("mediaMaxResolution", "_VALID_RESOLUTIONS"),
            ("mediaContainer", "_VALID_CONTAINERS"),
            ("mediaAudioFormat", "_VALID_AUDIO_FORMATS"),
            ("mediaAudioBitrate", "_VALID_AUDIO_BITRATES"),
            ("mediaSubtitles", "_VALID_SUBTITLES"),
            ("mediaPlaylist", "_VALID_PLAYLISTS"),
            ("mediaCookiesBrowser", "_VALID_BROWSERS"),
        ] {
            let allowed = engine_set(set);
            let Control::Choice(choices) = ROWS.iter().find(|r| r.key == key).unwrap().control else { panic!("{key}") };
            assert_eq!(choices.len(), allowed.len(), "{key}");
            assert!(choices.iter().all(|c| allowed.iter().any(|a| a == c.0)), "{key}: {allowed:?}");
        }
        for (value, _) in super::SOUNDS {
            assert!(NOTIFICATIONS.contains(&format!("\"{value}\":")), "the engine has no sound {value}");
        }
        for (value, _) in super::ROW_SIZES {
            assert!(REACT_SETTINGS.contains(&format!("\"{value}\"")), "row size {value}");
        }
        let themes: Vec<&str> = NAMED_THEMES.iter().map(|t| t.0).collect();
        assert!(themes.contains(&"midnight") && themes.contains(&"daylight"));
    }
}
