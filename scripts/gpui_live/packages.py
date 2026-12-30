"""Archive parts as one package: the keys stop on it and fold it, and its actions reach every part."""

from .session import Live

PARTS = ("slow.part1.rar", "slow.part2.rar")


def check(live: Live) -> None:
    wait, send = live.wait, live.send

    def states() -> set[str]:
        return {task["state"] for name, task in live.tasks().items() if name in PARTS}

    def rows() -> list[str]:
        return [name for name, task in live.tasks().items() if live.shown(f'id:"row-{task["id"]}"')]

    live.ready()
    live.add("alone.bin")
    wait("a single file completes", live.state("alone.bin", "completed"))
    live.copy(" ".join(f"{live.base}/{name}" for name in PARTS))
    send("key ctrl-n")
    send("frame 2")
    live.checked()
    live.click("add-url-submit")
    wait("both parts download", lambda: len(live.tasks()) == 3 and states() == {"downloading"}, settle=True)
    keys = {live.tasks()[name]["package_key"] for name in PARTS}
    assert len(keys) == 1 and None not in keys, keys
    package = f'package-{keys.pop()}'
    wait("they show as one closed package", lambda: live.shown(f'id:"{package}"') and not set(rows()) & set(PARTS))

    # The package is above the finished file, so it is the first stop.
    send("key down")
    send("frame 2")
    live.shot("1_closed")
    send("key right")
    send("frame 2")
    assert set(PARTS) <= set(rows()), "Right did not open the package"
    send("key right")
    send("frame 2")
    live.shot("2_open")
    send("key left")
    send("key left")
    send("frame 2")
    assert not set(rows()) & set(PARTS), "Left did not close the package"

    live.click(package, "right")
    live.click("ctx-pause")
    wait("Pause reaches every part", lambda: states() == {"paused"}, settle=True)
    live.shot("3_paused")
    live.click(package, "right")
    live.click("ctx-resume")
    wait("Resume reaches every part", lambda: states() <= {"downloading", "completed"})
    wait("the package completes", lambda: states() == {"completed"}, 60.0, settle=True)
    live.keep_archive()
    live.shot("4_done")
    live.click(package, "right")
    live.click("ctx-remove")
    live.click("del-confirm")
    wait("Remove takes the whole package and nothing else", lambda: set(live.tasks()) == {"alone.bin"})
