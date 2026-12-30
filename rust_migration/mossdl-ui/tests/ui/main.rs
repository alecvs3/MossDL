//! One binary for every UI test, so a change links once. Run part of it by name:
//! `cargo test --features driver --test ui live_engine`.

mod add;
mod background;
mod colours;
mod columns;
mod connections;
mod dialogs;
mod downloads;
mod media;
mod menus;
mod motion;
mod explore;
mod file_keys;
mod fuzz;
mod invariants;
mod logs;
mod notices;
mod page_menu;
mod language;
mod live_engine;
mod pages;
mod second_start;
mod keyboard_ways;
mod settings;
mod shell;
mod site_icons;
mod support;
mod tour;
mod wizard;
