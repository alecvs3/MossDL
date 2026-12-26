import os
import sys
from pathlib import Path

from engine.plugin_worker import FROZEN_WORKER_FLAG
from engine.tls import ensure_ssl_env


def run_provider_worker(argv: list[str]) -> int | None:
    """Run the frozen executable as an isolated provider worker.

    The packaged engine has no ``python -m engine.plugin_worker``, so
    ``engine.plugins.plugin_worker_command`` relaunches this executable with
    ``FROZEN_WORKER_FLAG``. This must dispatch before normal startup: otherwise
    the worker boots a second engine and answers provider RPC with
    ``unknown engine method``. Returns ``None`` when argv is not a worker launch.
    """
    if len(argv) < 2 or argv[1] != FROZEN_WORKER_FLAG:
        return None
    from engine.plugin_worker import main as worker_main
    return worker_main()


def main() -> None:
    ensure_ssl_env()
    worker_exit = run_provider_worker(sys.argv)
    if worker_exit is not None:
        raise SystemExit(worker_exit)

    from engine.service import serve
    from engine.telemetry import install_telemetry_hooks, telemetry_bus

    install_telemetry_hooks()
    is_native = len(sys.argv) > 1 and (
        sys.argv[1] == "--native"
        or sys.argv[1].startswith(("chrome-extension://", "edge-extension://"))
        or sys.argv[1].endswith(".json")
    )
    if is_native:
        if len(sys.argv) > 2 and sys.argv[1] == "--native":
            target_data_dir = sys.argv[2]
        else:
            from engine.cli import resolve_default_data_dir
            target_data_dir = resolve_default_data_dir()
    elif len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        target_data_dir = sys.argv[1]
    else:
        target_data_dir = str(Path.cwd() / ".transfer-manager")

    telemetry_bus.set_log_file(Path(target_data_dir) / "logs" / "engine.jsonl")
    telemetry_bus.record(
        level="INFO",
        subsystem="engine:boot",
        message="Transfer Manager Python engine launching",
        context={
            "pid": os.getpid(),
            "python_version": sys.version,
            "platform": sys.platform,
            "argv": sys.argv,
            "cwd": str(Path.cwd()),
            "data_dir": target_data_dir,
        },
    )

    if len(sys.argv) > 1 and (
        sys.argv[1] in {"browser-install", "browser-status", "browser-uninstall", "rpc",
                        "serve-http", "serve-native", "plugins", "resolve", "add", "import",
                        "download", "plugin"}
        or sys.argv[1].startswith("--") and sys.argv[1] != "--native"
    ):
        from engine.cli import main as cli_main
        raise SystemExit(cli_main(sys.argv[1:]))

    if is_native:
        from engine.browser_bridge import serve_native
        serve_native(target_data_dir)
    else:
        serve(target_data_dir)


if __name__ == "__main__":
    main()
