"""S01: Clean-profile Onboarding Wizard, Nested Escape Stack & Theme WCAG Contrast."""
from __future__ import annotations

from rust_migration.parity.scenarios import ScenarioContext, ScenarioSpec


def run(ctx: ScenarioContext) -> None:
    d = ctx.driver

    ctx.step("Verify WelcomeWizard opens on fresh profile with aria-modal")
    st = ctx.checkpoint("wizard_open")
    ctx.assert_true(st.wizard_visible, "Expected WelcomeWizard to open on fresh profile")

    # Nested Escape isolation guardrail (LanguagePicker inside WelcomeWizard)
    if d.name == "tauri-web":
        page = d.page  # type: ignore[attr-defined]
        wizard = page.locator("dialog.setup-wizard")
        ctx.assert_true(wizard.get_attribute("aria-modal") == "true", "WelcomeWizard missing aria-modal='true'")

        ctx.step("Open LanguagePicker inside wizard and verify opaque background")
        lang_btn = wizard.locator("button[aria-haspopup='listbox']")
        lang_btn.click()
        listbox = page.locator("div[role='listbox']")
        listbox.wait_for(state="visible", timeout=5000)
        bg = listbox.evaluate("el => getComputedStyle(el).backgroundColor")
        ctx.assert_true("0.028" not in bg and "0.035" not in bg, f"LanguagePicker background too transparent: {bg}")

        ctx.step("Press Escape once -> must close ONLY LanguagePicker, NOT WelcomeWizard")
        d.press_key("Escape")
        listbox.wait_for(state="hidden", timeout=3000)
        ctx.assert_true(wizard.is_visible(), "Escape inside LanguagePicker dismissed the parent WelcomeWizard!")

        ctx.step("Switch to Appearance step, pick Daylight theme, and Finish wizard")
        step_buttons = wizard.locator("nav.setup-steps button")
        step_buttons.nth(3).click()
        daylight = wizard.locator("button", has_text="Daylight")
        if daylight.count() > 0:
            daylight.first.click()
        d.wait_ms(150)
        step_buttons.nth(step_buttons.count() - 1).click()
        wizard.locator("footer button").last.click()
        wizard.wait_for(state="hidden", timeout=5000)
    else:
        d.click_button_text(r"Finish|Done|Get Started", within_modal=True)

    ctx.step("Verify Interactive Tour opens on Daylight with WCAG AA contrast >= 4.5")
    if d.name == "tauri-web":
        d.page.locator(".tour-card").wait_for(state="visible", timeout=5000)  # type: ignore[attr-defined]
    else:
        d.wait_ms(400)
    st_tour = ctx.checkpoint("tour_visible")
    ctx.assert_true(st_tour.tour_visible, "Interactive Tour did not open after finishing WelcomeWizard")
    ratio, info = d.measure_contrast(".tour-card", ".tour-title")
    ctx.assert_true(
        ratio >= 4.5,
        f"Tour card failed WCAG AA contrast (>=4.5): ratio={ratio:.2f}, info={info}",
    )
    ctx.step("Dismiss Tour via Escape and verify SQLite persistence")
    d.press_key("Escape")
    if d.name == "tauri-web":
        d.page.locator(".tour-card").wait_for(state="hidden", timeout=5000)  # type: ignore[attr-defined]
    d.wait_ms(250)

    saved = ctx.harness.db_settings()
    ctx.assert_true(saved["general"].get("onboardingCompleted") is True, "onboardingCompleted not persisted to SQLite")
    ctx.assert_true(saved["general"].get("tutorialCompleted") is True, "tutorialCompleted not persisted to SQLite")
    ctx.checkpoint("onboarding_complete")


SCENARIO = ScenarioSpec(
    id="s01_onboarding_and_themes",
    title="Fresh Onboarding, Nested Escape Isolation & Daylight WCAG Contrast",
    fresh_profile=True,
    run=run,
)
