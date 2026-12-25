"""Launch Studio on an ephemeral local port by default."""
import argparse
import asyncio
from pathlib import Path
import webbrowser

from .. import converted
from ..output import base_directory, setting
from .packages import registry


async def serve(options):
    from aiohttp import web
    from .imports import Library
    from .server import application

    profiles = {
        "match": converted.load("match", options.profiles, wildlife_dir=options.wildlife),
        "arena": converted.load("arena", options.profiles),
    }
    joint = profiles["match"]
    if options.wildlife is not None:
        converted.resolve_wildlife(joint, source=options.wildlife, mode="converted")
    else:
        # Validate AOE2_WILDLIFE_DIR is not empty when set.
        converted.wildlife_directory()
    catalog, labels = converted.script_catalog(joint) if options.ai_config else (None, ())
    manual = registry(options.ai_config, catalog, labels)
    library = None if options.builtin_only else Library(base_directory(options.data_dir), joint, manual)
    app = application(profiles, options.data_dir, manual, library)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", options.port).start()
        url = f"http://127.0.0.1:{runner.addresses[0][1]}/"
        print(f"AOE2 Sim Studio   {url}", flush=True)
        if not options.no_browser:
            webbrowser.open(url)
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--profiles", type=Path, help="parent directory of the verified live-v1 conversion")
    parser.add_argument("--wildlife", help="versioned wildlife release directory matching the verified rules")
    parser.add_argument("--ai-config", type=Path, help="trusted local script registry")
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--builtin-only", action="store_true", help="ignore the local script registry and imported packages")
    options = parser.parse_args()
    if options.builtin_only and options.ai_config:
        parser.error("choose --ai-config or --builtin-only")
    if not 0 <= options.port <= 65535:
        parser.error("port must be 0..65535")
    try:
        if not options.builtin_only and options.ai_config is None:
            local = setting(Path.cwd(), "AOE2_STUDIO_AI")
            if local:
                options.ai_config = Path(local)
        asyncio.run(serve(options))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        pass
    except ModuleNotFoundError as exc:
        if exc.name != "aiohttp":
            raise
        parser.error("Install the Studio extra first: python -m pip install .[studio]")


if __name__ == "__main__":
    main()
