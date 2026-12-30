"""Menus and tabs by keyboard, and what Windows tells a screen reader about the list."""

import json
import subprocess

from .packages import PARTS
from .session import Live

# Asks Windows itself (UI Automation), as Narrator does.
READ_ROWS = """
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$A = [System.Windows.Automation.AutomationElement]
$own = [System.Windows.Automation.PropertyCondition]::new($A::ProcessIdProperty, PID)
$window = $A::RootElement.FindFirst('Children', $own)
$all = $window.FindAll('Descendants', [System.Windows.Automation.Condition]::TrueCondition)
$rows = foreach ($e in $all) {
  $open = $null; $picked = $null; $p = $null
  if ($e.TryGetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$p)) { $open = "$($p.Current.ExpandCollapseState)" }
  if ($e.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$p)) { $picked = $p.Current.IsSelected }
  [pscustomobject]@{ kind = $e.Current.ControlType.ProgrammaticName; name = $e.Current.Name; open = $open; picked = $picked; focus = $e.Current.HasKeyboardFocus }
}
ConvertTo-Json -Compress -InputObject @($rows)
"""


def heard(live: Live) -> list[dict]:
    script = READ_ROWS.replace("PID)", f"{live.ui.proc.pid})")
    done = subprocess.run(["pwsh", "-NoProfile", "-Command", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0 and done.stdout.strip(), done.stderr
    return json.loads(done.stdout)


def check(live: Live) -> None:
    wait, send = live.wait, live.send

    def keys(*pressed: str) -> None:
        for key in pressed:
            send(f"key {key}")
            send("frame 2")

    def states() -> set[str]:
        return {task["state"] for name, task in live.tasks().items() if name in PARTS}

    live.ready()
    live.copy(" ".join(f"{live.base}/{name}" for name in PARTS))
    keys("ctrl-n")
    live.checked()
    live.click("add-url-submit")
    wait("both parts download", lambda: len(live.tasks()) == 2 and states() == {"downloading"}, settle=True)
    package = f'package-{live.tasks()[PARTS[0]]["package_key"]}'

    live.click(package, "right")
    keys("down")
    live.shot("1_menu")
    keys("escape")
    assert not live.shown('id:"context-menu"'), "Escape did not close the menu"
    live.click(package, "right")
    # Up goes to the last row; from there the first P is "Preview contents" and the second "Pause".
    keys("up", "p", "p", "enter")
    wait("Pause was chosen by its letter", lambda: states() == {"paused"}, settle=True)
    keys("home", "right")
    live.shot("2_rows")
    wanted = {"slow (2 parts)": ("Expanded", True), PARTS[0]: ("LeafNode", True), PARTS[1]: ("LeafNode", True)}
    rows = lambda: {row["name"].split(",")[0]: (row["open"], row["picked"]) for row in heard(live) if row["kind"].endswith("TreeItem")}
    # The window builds this only once somebody asks for it.
    wait("Windows knows each row, whether it is open and whether it is selected", lambda: rows() == wanted)

    live.go("settings")
    live.click("stab-plugins")
    wait("the sites are listed", lambda: live.shown('id:"plcat-all"'))
    live.click("plcat-all")
    keys("right")
    assert live.find('id:"plcat-cloud"')[0]["selected"], "Right did not open the next tab"
    live.shot("3_tabs")
