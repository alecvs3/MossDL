"""A sidebar that holds the page's download choices is no sidebar."""
from __future__ import annotations

from .choice_panels import Choice
from .dom_cleaner import CleanedElement
from .explore_mirror_choice import log


def release_from_sidebar(raw: list[CleanedElement], choices: list[Choice]) -> int:
    """Links in an "aside" are taken for page furniture. Those that the page's own download choices open are not.

    Everything else in the block stays where it was, and so does anything in a menu, header or footer.
    """
    opened = {choice.url for choice in choices}
    released = [el for el in raw if el.dom_region == "aside" and el.target_url in opened]
    for el in released:
        el.dom_region = ""
    if released:
        log("the sidebar holds the download choices", count=len(released))
    return len(released)
