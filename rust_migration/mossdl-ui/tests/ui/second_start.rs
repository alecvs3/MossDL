//! Links handed over by a second start of the program.

use gpui_kit::TestAppContext;
use serde_json::json;

use crate::support::*;

#[gpui_kit::test]
fn links_wait_in_the_add_window_and_join_those_already_there(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    let (again, starts) = async_channel::unbounded();
    cx.update(|window, cx| {
        let handle = window.window_handle();
        view.update(cx, |app, cx| app.follow_second_starts(starts, false, handle, cx));
    });

    again.try_send(vec![]).unwrap();
    draw(cx);
    assert!(view.read_with(cx, |app, _| app.model.modal_stack.is_empty()), "a start without links only comes to the front");

    let asked = |engine: &Recorder| -> Vec<String> {
        let sent = engine.sent().into_iter().filter(|(method, _)| method == "intake_analyze");
        sent.map(|(_, params)| params["url"].as_str().unwrap().to_string()).collect()
    };
    again.try_send(vec!["--hidden".into(), "https://host.test/a.zip".into()]).unwrap();
    draw(cx);
    assert!(view.read_with(cx, |app, _| app.model.modal_stack == ["Add URL"]));
    assert_eq!(asked(&engine), ["https://host.test/a.zip"]);

    engine.calls.lock().unwrap().clear();
    again.try_send(vec!["https://host.test/b.zip".into(), "https://host.test/a.zip".into()]).unwrap();
    draw(cx);
    let mut both = asked(&engine);
    both.sort();
    assert_eq!(both, ["https://host.test/a.zip", "https://host.test/b.zip"]);
    assert!(!engine.sent().iter().any(|(method, _)| method == "add_task"), "nothing is added unasked");
}
