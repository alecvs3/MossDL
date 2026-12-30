"""A site's page inside MossDL: the user presses its button, an advert stays out, and the file goes to Downloads."""

from .server import Files
from .session import Live

BUTTON = "position:absolute;left:100px;width:300px;height:60px"


class Handler(Files):
    pages = {
        # The button is far down, has no address, and first opens an advert from "another" site.
        "/file/made-up": f"""<!doctype html><title>Made-up host</title><body style="margin:0;height:2500px"><h1>Your file is ready</h1>
            <button style="{BUTTON};top:1200px" onclick="window.open('http://localhost:' + location.port + '/advert'); location.href='/step2'">Continue</button></body>""",
        "/step2": f"""<!doctype html><title>Step 2</title><body style="margin:0"><h1>Step two</h1>
            <a style="{BUTTON};top:300px;background:#cde" href="/get/pressed-tool.zip">Download now</a></body>""",
        "/advert": "<!doctype html><title>Advert</title><h1>Buy this</h1>",
    }


def check(live: Live) -> None:
    wait, click, send = live.wait, live.click, live.send

    def says() -> str:
        return live.label("page-window-says")

    def press(x: float, y: float) -> None:
        area = live.find('id:"page-window-picture"')[0]["bounds"]
        send(f"click {area['x'] + area['width'] * x:.0f} {area['y'] + area['height'] * y:.0f}")

    def menu_entry(words: str) -> str:
        found = [e for e in live.find("role:menuitem") if words in (e["label"] or "")]
        assert found, [e["label"] for e in live.find("role:menuitem")]
        return found[0]["path"][-1]

    live.ready()
    live.go("explore")
    live.fill("explore-address", f"{live.base}/file/made-up")
    send("key enter")
    wait("the page is looked up", lambda: live.find("role:treeitem") and not live.shown('id:"explore-stop"'), 60, settle=True)
    row = next(e["path"][-1] for e in live.find("role:treeitem") if e["path"][-1].startswith("xr-"))
    click(row, "right")
    click(menu_entry("Show the page"))
    wait("a window opens", lambda: live.shown('id:"page-window"'))
    wait("the page is shown", lambda: live.shown('id:"page-window-picture"'), 60)
    live.shot("1_page")
    print("   ", live.find('id:"page-window-picture"')[0]["bounds"], says())
    send("key pagedown")
    send("key pagedown")
    send("wait 2500")
    live.shot("2_scrolled")
    # 1200 px down the page, after two pages of 600.
    press(250 / 1100, 30 / 720)
    wait("the button leads on, and the advert's tab is gone", lambda: "advert" in says(), 20, settle=True)
    live.shot("3_step_two")
    assert live.shown('id:"page-window"')
    press(250 / 1100, 330 / 720)
    wait("the file goes to Downloads", lambda: "pressed-tool.zip" in live.tasks(), 30)
    wait("the window closes", lambda: not live.shown('id:"page-window"'))
    wait("it completes", live.state("pressed-tool.zip", "completed"), 30, settle=True)
    live.shot("4_added")
    assert not any("/advert" in task["source_url"] for task in live.tasks().values())

    # Nobody looks at it any more after leaving Explore, and Escape closes it, also while the page is still loading.
    row = next(e["path"][-1] for e in live.find("role:treeitem") if e["path"][-1].startswith("xr-"))
    click(row, "right")
    click(menu_entry("Show the page"))
    wait("it opens again", lambda: live.shown('id:"page-window"'))
    live.go("downloads")
    send("wait 1500")
    live.go("explore")
    assert not live.shown('id:"page-window"')
    click(row, "right")
    click(menu_entry("Show the page"))
    wait("and again", lambda: live.shown('id:"page-window"'))
    send("key escape")
    send("frame 2")
    assert not live.shown('id:"page-window"')
