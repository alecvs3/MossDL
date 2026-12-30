//! MossDL's native desktop app.
//!
//! `--demo` shows sample data without an engine (used by the screenshot checks); `--data-dir`
//! chooses another data folder; `--native-only` never starts Python.
//! `python scripts/verify_gpui_ui.py` takes real D3D11 screenshots.

use std::path::PathBuf;

use gpui_kit::*;
use mossdl_engine_host::{EngineHost, HostConfig};
use mossdl_platform_shell::win_instance::{self, InstanceRole};
use mossdl_ui::boot_look::paint_like_last_time;
use mossdl_ui::crash::{self, Crashed};
use mossdl_ui::crash_view::{CrashView, CRASH_WINDOW};
use mossdl_ui::offscreen::{place_out_of_sight, starts_shown};
use mossdl_ui::seed::demo_model;
use mossdl_ui::shell_view::MossdlAppView;
use mossdl_ui::telemetry::{run_headless_bench, UiTelemetry};
use mossdl_ui::theme::sync_gpui_theme;
use mossdl_ui::tray::Tray;
use mossdl_ui::window_look::drawn_theme;
use mossdl_ui_model::shell::AppUiModel;
use std::sync::Arc;

fn parse_flag_value(args: &[String], flag: &str) -> Option<PathBuf> {
    args.windows(2)
        .find(|w| w[0] == flag)
        .map(|w| PathBuf::from(&w[1]))
}

/// Kept apart from the released app's folder until the native app replaces it.
fn default_data_dir() -> PathBuf {
    let base = if cfg!(windows) {
        std::env::var_os("APPDATA").map(PathBuf::from)
    } else {
        let home = std::env::var_os("HOME").map(PathBuf::from);
        let data = if cfg!(target_os = "macos") { "Library/Application Support" } else { ".local/share" };
        std::env::var_os("XDG_DATA_HOME").map(PathBuf::from).or(home.map(|home| home.join(data)))
    };
    base.unwrap_or_else(std::env::temp_dir).join("ai.transfer.manager-native")
}

fn released_data_dir() -> PathBuf {
    default_data_dir().with_file_name("ai.transfer.manager")
}

/// The checks listen on a port of their own, because 9666 may belong to the installed app.
fn checked_cnl_port() -> Option<u16> {
    if cfg!(feature = "driver") { std::env::var("MOSSDL_DRIVER_CNL_PORT").ok()?.parse().ok() } else { None }
}

fn host_config(args: &[String]) -> HostConfig {
    let exe_dir = std::env::current_exe().ok().and_then(|exe| Some(exe.parent()?.to_path_buf()));
    let installed = exe_dir.clone().filter(|dir| dir.join("resources").is_dir());
    let checkout = exe_dir.iter().flat_map(|dir| dir.ancestors()).find(|dir| dir.join("engine/service.py").is_file());
    HostConfig {
        data_dir: parse_flag_value(args, "--data-dir").unwrap_or_else(default_data_dir),
        workspace: if installed.is_some() { None } else { checkout.map(PathBuf::from) },
        resource_dir: installed,
        cnl_port: checked_cnl_port(),
        native_only: args.iter().any(|arg| arg == "--native-only"),
        // This app only; the Tauri app keeps the shared default. The variable is the way back, without a new build.
        rust_starts_all: std::env::var("MOSSDL_SCHEDULER").as_deref() != Ok("rust_direct"),
    }
}

fn parse_driver_size() -> Size<Pixels> {
    if let Ok(raw) = std::env::var("GPUI_KIT_DRIVER_SIZE") {
        let parts: Vec<&str> = raw.split(['x', 'X']).collect();
        if parts.len() == 2 {
            if let (Ok(w), Ok(h)) = (parts[0].trim().parse::<f32>(), parts[1].trim().parse::<f32>()) {
                if w >= 320.0 && h >= 240.0 {
                    return size(px(w), px(h));
                }
            }
        }
    }
    size(px(1280.0), px(820.0))
}

/// The window of a program that only tells about a crash: no engine, no lock on the data folder, no crash window of its own.
fn show_crash(crashed: Crashed, data_dir: PathBuf, offscreen: bool) {
    gpui_kit::application().with_assets(mossdl_ui::icons::Assets).run(move |cx: &mut App| {
        gpui_kit::init(cx);
        let mut model = AppUiModel::default();
        paint_like_last_time(&mut model, data_dir);
        mossdl_ui::i18n::use_language(model.settings.get_str("appearance", "language").unwrap_or_default());
        let (width, height) = CRASH_WINDOW;
        let wanted = size(px(width), px(height));
        let bounds = Bounds::centered(None, wanted, cx);
        let options = WindowOptions {
            window_bounds: Some(WindowBounds::Windowed(bounds)),
            show: starts_shown(offscreen),
            focus: !offscreen,
            titlebar: Some(TitlebarOptions { title: Some("MossDL".into()), ..Default::default() }),
            ..Default::default()
        };
        gpui_kit::open_window(options, cx, move |window, cx| {
            if offscreen {
                place_out_of_sight(wanted, window, cx);
            }
            let dark = matches!(window.appearance(), WindowAppearance::Dark | WindowAppearance::VibrantDark);
            let theme = drawn_theme(&model.theme, dark).to_string();
            sync_gpui_theme(&theme, None, model.zoom_percent, None, cx);
            cx.new(|_| CrashView::new(crashed, &theme))
        })
        .detach_and_log_err(cx);
    });
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.iter().any(|a| a == "--bench") {
        let report = run_headless_bench(250, 120);
        println!("{}", serde_json::to_string_pretty(&report).unwrap());
        return;
    }
    if args.iter().any(|a| a == "--bench-draw") {
        let rows = parse_flag_value(&args, "--bench-draw")
            .and_then(|p| p.to_str()?.parse::<usize>().ok())
            .unwrap_or(250);
        mossdl_ui::draw_bench::run_draw_bench(rows);
        return;
    }

    let fresh_profile = args.iter().any(|a| a == "--fresh-profile");
    let hidden = args.iter().any(|a| a == "--hidden");
    let offscreen = args.iter().any(|a| a == "--offscreen");
    let log_path = parse_flag_value(&args, "--log-path");
    let demo = fresh_profile || args.iter().any(|a| a == "--demo");
    if let Some(crashed) = crash::crashed(&args) {
        return show_crash(crashed, host_config(&args).data_dir, offscreen);
    }
    let resolved_log = log_path.clone().unwrap_or_else(UiTelemetry::default_log_path);
    eprintln!("[mossdl-ui] telemetry JSONL log -> {}", resolved_log.display());

    mossdl_platform_shell::win_dwm::apply_dark_menu_theme(true);

    let config = host_config(&args);
    let data_dir = config.data_dir.clone();
    // Before the engine: two of them must never work on the same data folder.
    let _instance = match (!demo).then(|| win_instance::acquire(&data_dir, &args[1..])) {
        Some(InstanceRole::Forwarded) => return,
        Some(InstanceRole::Primary(guard)) => Some(guard),
        None => None,
    };
    // The first start takes over the settings of the current app; `--carry-from` names another folder.
    let other = parse_flag_value(&args, "--carry-from").or_else(|| (data_dir == default_data_dir()).then(released_data_dir));
    if let Some(other) = other.filter(|_| !demo) {
        match mossdl_engine_host::carry_settings(&other, &data_dir) {
            Ok(true) => eprintln!("[mossdl-ui] [CARRY_OVER] settings taken from {}", other.display()),
            Ok(false) => {}
            Err(error) => eprintln!("[mossdl-ui] [CARRY_OVER] {} not read: {error}", other.display()),
        }
    }
    if !demo {
        crash::watch(&data_dir, args[1..].to_vec());
    }
    let (started_again, starts) = async_channel::unbounded();
    if !demo {
        win_instance::serve(&data_dir, move |args| {
            if started_again.try_send(args).is_err() {
                eprintln!("[mossdl-ui] MossDL was started again while this window was closing");
            }
        });
    }
    // Before the engine starts its helpers from these folders.
    if let Some(resources) = config.resource_dir.as_ref().filter(|_| !demo) {
        let report = mossdl_platform_shell::bundle_prune::prune_managed_bundles(resources, &data_dir, env!("CARGO_PKG_VERSION"));
        if report.files_removed > 0 || report.dirs_removed > 0 || !report.errors.is_empty() || !report.skipped.is_empty() {
            eprintln!(
                "[mossdl-ui] [BUNDLE_PRUNE] files={} folders={} skipped={:?} errors={:?}",
                report.files_removed, report.dirs_removed, report.skipped, report.errors
            );
        }
    }
    let engine = if demo {
        None
    } else {
        match EngineHost::start(config, Arc::new(|_, _| {})) {
            Ok(engine) => Some(engine),
            Err(error) => {
                eprintln!("[mossdl-ui] the engine could not start: {error}");
                std::process::exit(1);
            }
        }
    };

    gpui_kit::application()
        .with_assets(mossdl_ui::icons::Assets)
        .run(move |cx: &mut App| {
            gpui_kit::init(cx);

            let mut initial_model = if demo { demo_model(fresh_profile) } else { AppUiModel::default() };
            if let Some(engine) = engine.clone() {
                paint_like_last_time(&mut initial_model, data_dir.clone());
                let data_dir = data_dir.clone();
                cx.on_app_quit(move |_| {
                    engine.shutdown();
                    crash::ended_well(&data_dir);
                    mossdl_ui::updates::install_pending();
                    async {}
                })
                .detach();
            }

            sync_gpui_theme(&initial_model.theme, None, initial_model.zoom_percent, None, cx);

            let win_size = parse_driver_size();
            let bounds = Bounds::centered(None, win_size, cx);
            let options = WindowOptions {
                window_bounds: Some(WindowBounds::Windowed(bounds)),
                show: !hidden && starts_shown(offscreen),
                focus: !hidden && !offscreen,
                titlebar: Some(TitlebarOptions {
                    title: Some("MossDL".into()),
                    appears_transparent: true,
                    traffic_light_position: Some(point(px(12.0), px(11.0))),
                }),
                window_min_size: Some(size(px(720.0), px(600.0))),
                app_owns_titlebar_drag: true,
                ..Default::default()
            };
            gpui_kit::open_window(options, cx, move |window, cx| {
                let handle = window.window_handle();
                if offscreen && !hidden {
                    place_out_of_sight(win_size, window, cx);
                }
                cx.new(|cx| {
                    let mut v = MossdlAppView::with_log_path(initial_model, log_path.clone(), cx);
                    v.quiet = offscreen;
                    if let Some(engine) = engine {
                        v.connect(engine, cx);
                        v.keep_explore_in(data_dir.clone());
                        v.keep_zoom_in(data_dir.clone());
                        v.keep_columns_in(data_dir.clone());
                        v.keep_look_in(data_dir.clone());
                        v.keep_logs_in(data_dir.clone());
                        if cfg!(debug_assertions) {
                            v.count_log_problems(cx);
                        }
                        v.watch_for_whats_new();
                        v.report_last_crash(&data_dir, cx);
                        v.look_for_updates_soon(cx);
                        v.follow_second_starts(starts, !offscreen, handle, cx);
                        let (answered, answers) = async_channel::unbounded();
                        cx.set_app_identity("ai.transfer.manager-native", "MossDL");
                        cx.on_system_notification_response(move |answer, _| {
                            if answered.try_send(answer).is_err() {
                                eprintln!("[mossdl-ui] [NOTICE] clicked while the window was closing");
                            }
                        });
                        v.follow_notices(answers, !offscreen, handle, cx);
                        let (clicked, clicks) = async_channel::unbounded();
                        let tray = Tray::create(clicked).map_err(|error| eprintln!("[mossdl-ui] [TRAY] no icon: {error}"));
                        v.follow_tray(tray.ok(), clicks, handle, cx);
                        let view = cx.weak_entity();
                        window.on_window_should_close(cx, move |_, cx| {
                            view.update(cx, |view, cx| {
                                let closes = view.may_close(cx);
                                if closes {
                                    view.close_log_window(cx);
                                }
                                closes
                            })
                            .unwrap_or(true)
                        });
                    } else {
                        v.load_samples();
                    }
                    v
                })
            })
            .detach_and_log_err(cx);
        });
}
