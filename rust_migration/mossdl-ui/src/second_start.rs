//! MossDL was started again while it runs: come to the front and offer the links it was given.

use async_channel::Receiver;
use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;

use crate::add_actions::ADD_DIALOG;
use crate::add_links::split_links;
use crate::shell_view::MossdlAppView;

/// The web and magnet links among the arguments. Options such as `--hidden` are not for us.
fn links_in(args: &[String]) -> Vec<String> {
    let given: Vec<&str> = args.iter().map(String::as_str).filter(|arg| !arg.starts_with('-')).collect();
    split_links(&given.join("\n"))
}

impl MossdlAppView {
    /// `to_front` is off for the off-screen window of the checks, which must not take the keyboard.
    pub fn follow_second_starts(&mut self, starts: Receiver<Vec<String>>, to_front: bool, handle: AnyWindowHandle, cx: &mut Context<Self>) {
        cx.spawn(async move |this, cx| {
            while let Ok(args) = starts.recv().await {
                let Ok(hwnd) = this.update(cx, |this, _| this.hwnd) else { return };
                // Not inside `update`: Windows calls back into the window while it is being shown.
                Self::show_again(hwnd, to_front);
                let told = this.update(cx, |this, cx| {
                    let links = links_in(&args);
                    if !links.is_empty() {
                        this.with_window(handle, cx, move |this, window, cx| this.offer_links(links, window, cx));
                    }
                });
                if told.is_err() {
                    return;
                }
            }
        })
        .detach();
    }

    /// Puts links in the Add window, after those already there, so that nothing starts unasked.
    pub(crate) fn offer_links(&mut self, links: Vec<String>, window: &mut Window, cx: &mut Context<Self>) {
        let open = self.model.modal_stack.iter().any(|m| m == ADD_DIALOG);
        let mut all: Vec<String> = match &self.add_ui.inputs {
            Some(inputs) if open => split_links(&inputs.links.read(cx).value()),
            _ => Vec::new(),
        };
        if !open {
            self.dispatch_with_window(UiAction::OpenModal(ADD_DIALOG.into()), Some(window), cx);
        }
        for link in links {
            if !all.contains(&link) {
                all.push(link);
            }
        }
        self.set_links(all.join("\n"), window, cx);
    }
}

#[cfg(test)]
mod tests {
    use super::links_in;

    #[test]
    fn only_links_are_taken_from_the_arguments() {
        let args = ["--hidden", "https://host.test/a.zip", "--data-dir", "D:/x", "https://host.test/b.zip"].map(String::from);
        assert_eq!(links_in(&args), ["https://host.test/a.zip", "https://host.test/b.zip"]);
        assert!(links_in(&[]).is_empty());
    }
}
