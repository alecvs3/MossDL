"""Run with python tests/headless/livewire_modal.py against npm run dev."""

from playwright.sync_api import expect, sync_playwright


def main():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.set_default_timeout(6000)
        # Keep the real dev entrypoint and CSS, isolate the wizard from desktop IPC.
        page.route("**/src/App.tsx*", lambda route: route.fulfill(
            content_type="text/javascript",
            body='export { WelcomeWizard as default } from "/src/figma/components/WelcomeWizard.tsx";',
        ))
        page.goto("http://localhost:1420/")
        wizard = page.locator("dialog.setup-wizard:modal")
        expect(wizard).to_be_visible()
        mark = page.get_by_role("button", name="Mark", exact=True)
        mark.click()
        note = page.get_by_placeholder("What felt slow or broken? (Enter)")
        note.fill("draft")
        page.evaluate("""() => {
            const other = document.createElement("dialog");
            other.id = "other";
            other.textContent = "Second modal";
            document.body.prepend(other);
            other.showModal();
        }""")
        expect(page.locator("#other input")).to_have_value("draft")
        note.click()
        page.keyboard.press("Escape")
        expect(note).to_have_count(0)
        expect(page.locator("#other:modal")).to_be_visible()
        page.locator("#other").evaluate("el => el.remove()")
        page.get_by_role("button", name="X-Ray", exact=True).click()
        expect(wizard.locator("[data-livewire-hud]:popover-open")).to_have_count(1)
        page.keyboard.press("Control+Shift+m")
        expect(note).to_be_focused()
        page.keyboard.press("Escape")
        expect(wizard).to_be_visible()
        wizard.evaluate("el => el.close()")
        mark.click()
        expect(note).to_be_focused()
        browser.close()


if __name__ == "__main__":
    main()
