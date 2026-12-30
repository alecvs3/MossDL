//! Offline unit tests for Tier 1 extractors, Tier 2 CLI builders/parsers, proxy forwarding,
//! and AGENTS.md #5 fallback telemetry. Zero network calls.

use super::tier1_fast::{
    classify_url, parse_archive_org_metadata, parse_buzzheavier_response, parse_dash_manifest,
    parse_gofile_json, parse_hls_manifest, parse_imgur_json, parse_oembed_json,
    parse_opengraph_html, parse_pixeldrain_list_json, parse_reddit_json, Tier1Candidate,
    Tier1Classification,
};
use super::tier2_cli::{
    build_gallerydl_command, build_ytdlp_command, parse_gallerydl_json, parse_ytdlp_json,
    resolve_tool_binary, CliOptions, CliToolKind,
};
use super::{FallbackReason, MediaRouter, MediaTier, RouterCapabilities, StreamKind};
use std::collections::BTreeMap;
use std::path::PathBuf;

#[test]
fn tier1_classifiers_cover_direct_and_fetch_hosts() {
    match classify_url("https://pixeldrain.com/u/AbCd1234", Some("socks5://127.0.0.1:9050")) {
        Tier1Classification::DirectPlan { candidate, plan } => {
            assert_eq!(candidate, Tier1Candidate::Pixeldrain);
            assert_eq!(plan.streams[0].url, "https://pixeldrain.com/api/file/AbCd1234");
            assert_eq!(plan.proxy_url.as_deref(), Some("socks5://127.0.0.1:9050"));
        }
        other => panic!("expected Pixeldrain DirectPlan, got {other:?}"),
    }
    assert!(matches!(
        classify_url("https://files.catbox.moe/sample.mp4", None),
        Tier1Classification::DirectPlan { candidate: Tier1Candidate::Catbox, .. }
    ));
    assert!(matches!(
        classify_url("https://litter.catbox.moe/tmp99.zip", None),
        Tier1Classification::DirectPlan { candidate: Tier1Candidate::Litterbox, .. }
    ));
    assert!(matches!(
        classify_url("https://www.reddit.com/r/rust/comments/abc123/demo/", None),
        Tier1Classification::NeedsFetch { candidate: Tier1Candidate::Reddit, ref fetch_url }
            if fetch_url == "https://www.reddit.com/r/rust/comments/abc123/demo.json?raw_json=1"
    ));
    assert!(matches!(
        classify_url("https://gofile.io/d/XyZ987", None),
        Tier1Classification::NeedsFetch { candidate: Tier1Candidate::Gofile, ref fetch_url }
            if fetch_url == "https://api.gofile.io/contents/XyZ987"
    ));
    assert!(matches!(
        classify_url("https://archive.org/details/nasa_apollo_11", None),
        Tier1Classification::NeedsFetch { candidate: Tier1Candidate::ArchiveOrg, ref fetch_url }
            if fetch_url == "https://archive.org/metadata/nasa_apollo_11"
    ));
    assert!(matches!(
        classify_url("https://buzzheavier.com/f/a1b2c3d4", None),
        Tier1Classification::NeedsFetch { candidate: Tier1Candidate::Buzzheavier, ref fetch_url }
            if fetch_url == "https://buzzheavier.com/a1b2c3d4/download"
    ));
}

#[test]
fn hls_and_dash_manifests_parse_and_reject_drm() {
    let master = "#EXTM3U\n\
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"aac\",URI=\"audio/en.m3u8\"\n\
#EXT-X-MEDIA:TYPE=SUBTITLES,LANGUAGE=\"en\",URI=\"subs/en.m3u8\"\n\
#EXT-X-STREAM-INF:BANDWIDTH=1200000,RESOLUTION=854x480,CODECS=\"avc1\"\nlow/index.m3u8\n\
#EXT-X-STREAM-INF:BANDWIDTH=5500000,RESOLUTION=1920x1080,CODECS=\"avc1\"\nhigh/index.m3u8\n";
    let hls = parse_hls_manifest("https://cdn.example/live/master.m3u8", master, None).unwrap();
    assert_eq!(hls.streams[0].url, "https://cdn.example/live/high/index.m3u8");
    assert_eq!(hls.streams[0].height, Some(1080));
    assert_eq!(hls.subtitles.len(), 1);

    let media = "#EXTM3U\n#EXT-X-MAP:URI=\"init.mp4\"\n#EXTINF:6.0,\nseg0.m4s\n#EXTINF:6.0,\nseg1.m4s\n";
    let mplan = parse_hls_manifest("https://cdn.example/vod/index.m3u8", media, None).unwrap();
    assert_eq!(mplan.segments.len(), 3);
    assert_eq!(mplan.segments[0], "https://cdn.example/vod/init.mp4");

    let mpd = r#"<MPD><BaseURL>https://media.example/dash/</BaseURL><Period>
      <AdaptationSet mimeType="video/mp4">
        <Representation id="v720" bandwidth="2500000" width="1280" height="720"><BaseURL>v720.mp4</BaseURL></Representation>
        <Representation id="v1080" bandwidth="5000000" width="1920" height="1080"><BaseURL>v1080.mp4</BaseURL></Representation>
      </AdaptationSet>
      <AdaptationSet mimeType="audio/mp4">
        <Representation id="a128" bandwidth="128000"><BaseURL>a128.m4a</BaseURL></Representation>
      </AdaptationSet></Period></MPD>"#;
    let dash = parse_dash_manifest("https://media.example/dash/stream.mpd", mpd, None).unwrap();
    assert!(dash.requires_ffmpeg_mux);
    let pair = dash.mux_pair.as_ref().unwrap();
    assert_eq!(pair.video.url, "https://media.example/dash/v1080.mp4");
    assert_eq!(pair.audio.url, "https://media.example/dash/a128.m4a");

    let drm = r#"<MPD><ContentProtection schemeIdUri="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed"/></MPD>"#;
    assert_eq!(parse_dash_manifest("https://m.example/d.mpd", drm, None).unwrap_err().0, FallbackReason::CaptchaOrAuthRequired);
}

#[test]
fn reddit_imgur_hosters_and_archive_parsers_work_offline() {
    let rvid = r#"[{"data":{"children":[{"data":{"title":"Demo",
        "secure_media":{"reddit_video":{"fallback_url":"https://v.redd.it/x/DASH_1080.mp4","hls_url":"https://v.redd.it/x/HLS.m3u8?a=1&amp;b=2","width":1920,"height":1080}}
    }}]}}]"#;
    let rp = parse_reddit_json("https://www.reddit.com/r/rust/comments/x/d", rvid, None).unwrap();
    assert_eq!(rp.streams[0].url, "https://v.redd.it/x/DASH_1080.mp4");
    assert_eq!(rp.streams[1].url, "https://v.redd.it/x/HLS.m3u8?a=1&b=2");

    let rimg = r#"{"data":{"children":[{"data":{"title":"Pic","url_overridden_by_dest":"https://i.redd.it/abc.jpg"}}]}}"#;
    let rpi = parse_reddit_json("https://www.reddit.com/r/pics/comments/p/p", rimg, None).unwrap();
    assert_eq!(rpi.streams[0].kind, StreamKind::Image);

    let rgal = r#"{"data":{"children":[{"data":{"title":"Gal","is_gallery":true,
        "gallery_data":{"items":[{"media_id":"m1"},{"media_id":"m2"}]},
        "media_metadata":{"m1":{"s":{"u":"https://preview.redd.it/1.jpg?a=1&amp;b=2","x":800,"y":600}},"m2":{"s":{"u":"https://preview.redd.it/2.png","x":1024,"y":768}}}
    }}]}}"#;
    let rpg = parse_reddit_json("https://www.reddit.com/r/pics/comments/g/p", rgal, None).unwrap();
    assert_eq!(rpg.streams.len(), 2);
    assert_eq!(rpg.streams[0].url, "https://preview.redd.it/1.jpg?a=1&b=2");

    let imgur = r#"{"data":{"title":"Cats","images":[{"id":"i1","link":"https://i.imgur.com/i1.gif","mp4":"https://i.imgur.com/i1.mp4","size":4096}]}}"#;
    assert_eq!(parse_imgur_json("https://imgur.com/a/abc", imgur, None).unwrap().streams[0].url, "https://i.imgur.com/i1.mp4");

    let gf = r#"{"status":"ok","data":{"name":"Rel","children":{"f1":{"type":"file","name":"app.zip","link":"https://s1.gofile.io/app.zip","size":9999}}}}"#;
    assert_eq!(parse_gofile_json("https://gofile.io/d/1", gf, None).unwrap().streams[0].filename.as_deref(), Some("app.zip"));
    assert_eq!(parse_gofile_json("https://gofile.io/d/1", r#"{"status":"error-passwordRequired"}"#, None).unwrap_err().0, FallbackReason::CaptchaOrAuthRequired);

    let pd = r#"{"success":true,"title":"Alb","files":[{"id":"f99","name":"clip.mp4","size":2048,"mime_type":"video/mp4"}]}"#;
    assert_eq!(parse_pixeldrain_list_json("https://pixeldrain.com/l/a", pd, None).unwrap().streams[0].url, "https://pixeldrain.com/api/file/f99");

    let bh = parse_buzzheavier_response("https://buzzheavier.com/abc", Some("https://dl.buzzheavier.com/file.bin"), "", None).unwrap();
    assert_eq!(bh.streams[0].url, "https://dl.buzzheavier.com/file.bin");

    let arch = r#"{"metadata":{"identifier":"apollo11","title":"Apollo 11"},"files":[
        {"name":"apollo11_meta.xml","source":"metadata","size":"120"},
        {"name":"landing.mp4","source":"original","size":"5000000"}]}"#;
    let ap = parse_archive_org_metadata("https://archive.org/details/apollo11", arch, None).unwrap();
    assert_eq!(ap.streams.len(), 1);
    assert_eq!(ap.streams[0].filesize, Some(5_000_000));
}

#[test]
fn opengraph_and_oembed_parsers_handle_media_and_captcha() {
    let html = r#"<meta property="og:title" content="Demo &amp; Clip"/>
        <meta property="og:video:secure_url" content="https://cdn.example/demo.mp4"/>
        <meta property="og:image" content="/thumb.jpg"/>"#;
    let og = parse_opengraph_html("https://example.com/watch/1", html, None).unwrap();
    assert_eq!(og.title.as_deref(), Some("Demo & Clip"));
    assert_eq!(og.streams[0].url, "https://cdn.example/demo.mp4");
    assert_eq!(og.thumbnail.as_deref(), Some("https://example.com/thumb.jpg"));
    assert_eq!(parse_opengraph_html("https://example.com/", "<div class='cf-turnstile'></div>", None).unwrap_err().0, FallbackReason::CaptchaOrAuthRequired);

    let oe = parse_oembed_json("https://example.com/p/1", r#"{"type":"photo","title":"Sun","url":"https://img.example/s.jpg","width":1600,"height":900}"#, None).unwrap();
    assert_eq!(oe.streams[0].kind, StreamKind::Image);
}

#[test]
fn tier2_cli_builders_and_parsers_forward_proxy_and_extract_plans() {
    let mut headers = BTreeMap::new();
    headers.insert("Referer".to_string(), "https://example.com".to_string());
    let opts = CliOptions {
        proxy_url: Some("http://127.0.0.1:8080".into()),
        cookies_file: Some(PathBuf::from("/tmp/cookies.txt")),
        user_agent: Some("MossDL/0.6".into()),
        extra_headers: headers,
        playlist_limit: None,
    };
    let ytdlp_bin = resolve_tool_binary(&PathBuf::from("/data/media-tools"), CliToolKind::YtDlp);
    let inv = build_ytdlp_command(&ytdlp_bin, "https://www.youtube.com/watch?v=dQw4w9WgXcQ", &opts);
    assert_eq!(&inv.args[0..3], &["-J", "--no-download", "--no-warnings"][..]);
    assert!(inv.args.windows(2).any(|w| w == ["--proxy", "http://127.0.0.1:8080"]));

    let gdl_bin = resolve_tool_binary(&PathBuf::from("/data/media-tools"), CliToolKind::GalleryDl);
    let ginv = build_gallerydl_command(&gdl_bin, "https://www.pixiv.net/artworks/12345", &opts);
    assert_eq!(ginv.args[0], "-j");
    assert!(ginv.args.windows(2).any(|w| w == ["--proxy", "http://127.0.0.1:8080"]));

    let ytdlp_stdout = r#"{"title":"Sample 4K","extractor":"youtube","http_headers":{"User-Agent":"Mozilla/5.0"},
        "subtitles":{"en":[{"ext":"vtt","url":"https://subs.example/en.vtt"}]},
        "formats":[
            {"format_id":"140","ext":"m4a","vcodec":"none","acodec":"mp4a.40.2","abr":128.0,"filesize":3000000,"url":"https://rr1.example/a.m4a"},
            {"format_id":"137","ext":"mp4","vcodec":"avc1.640028","acodec":"none","tbr":4200.0,"width":1920,"height":1080,"filesize":45000000,"url":"https://rr1.example/v.mp4"}
        ]}"#;
    let yplan = parse_ytdlp_json("https://www.youtube.com/watch?v=abc", ytdlp_stdout, Some("http://127.0.0.1:8080")).unwrap();
    assert_eq!(yplan.tier, MediaTier::Tier2CliMetadata);
    assert!(yplan.requires_ffmpeg_mux);
    assert_eq!(yplan.subtitles.len(), 1);
    let pair = yplan.mux_pair.as_ref().unwrap();
    assert_eq!(pair.video.format_id.as_deref(), Some("137"));
    assert_eq!(pair.audio.format_id.as_deref(), Some("140"));
    assert_eq!(pair.target_container, "mp4");

    let gdl_stdout = r#"[[2,{"category":"pixiv","title":"Art #1"}],[3,"https://i.pximg.net/p0.png",{"filename":"p0","extension":"png","filesize":120000,"_http_headers":{"Referer":"https://www.pixiv.net/"}}]]"#;
    let gplan = parse_gallerydl_json("https://www.pixiv.net/artworks/1", gdl_stdout, None).unwrap();
    assert_eq!(gplan.extractor, "gallery_dl:pixiv");
    assert_eq!(gplan.streams[0].filename.as_deref(), Some("p0.png"));
    assert_eq!(gplan.streams[0].headers.get("Referer").map(String::as_str), Some("https://www.pixiv.net/"));
}

#[test]
fn media_router_enforces_explicit_fallback_telemetry_with_zero_silent_bails() {
    let router = MediaRouter::default();
    let fast = router.route_url("https://pixeldrain.com/u/fast123", None);
    assert_eq!(fast.selected_tier, MediaTier::Tier1RustFast);
    assert!(fast.fallback_reason.is_none());
    assert!(fast.transitions.is_empty());

    let yt = router.route_url("https://www.youtube.com/watch?v=abc", None);
    assert_eq!(yt.selected_tier, MediaTier::Tier2CliMetadata);
    assert_eq!(yt.tier2_tool, Some(CliToolKind::YtDlp));
    assert_eq!(yt.fallback_reason, Some(FallbackReason::SignatureChallengeRequired));
    assert_eq!(yt.telemetry_json()["fallback_code"], "sig_challenge");

    let pixiv = router.route_url("https://www.pixiv.net/artworks/999", None);
    assert_eq!(pixiv.tier2_tool, Some(CliToolKind::GalleryDl));
    assert_eq!(pixiv.fallback_reason, Some(FallbackReason::UnsupportedHost));

    let no_bins = MediaRouter::new(RouterCapabilities {
        has_ytdlp: false,
        has_gallery_dl: false,
        allow_python_fallback: true,
    });
    let cascaded = no_bins.route_url("https://www.youtube.com/watch?v=abc", None);
    assert_eq!(cascaded.selected_tier, MediaTier::Tier3PythonWorker);
    assert_eq!(cascaded.fallback_reason, Some(FallbackReason::BinaryUnavailable));
    assert_eq!(cascaded.transitions.len(), 2);

    let escalated = router.escalate_tier2_failure(&yt, FallbackReason::CliExecutionFailed, "exit 1");
    assert_eq!(escalated.selected_tier, MediaTier::Tier3PythonWorker);
    assert_eq!(escalated.transitions.len(), 2);
    assert_eq!(escalated.transitions[1].reason_code, "cli_execution_failed");
}
