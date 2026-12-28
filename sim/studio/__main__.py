"""Launch Studio on an ephemeral local port by default."""
import argparse
import asyncio
from pathlib import Path
import webbrowser

from .. import converted
from ..native.runtime import NativeHost
from ..output import base_directory, setting
from .packages import registry


def _native_host(options):
    if options.no_native:
        return NativeHost.python_only(reason="本次以 --no-native 启动，仅使用 Python 后端")
    root = Path.cwd()
    lib = options.native_library
    mods = options.native_modules
    presets = list(options.native_preset or ())
    if lib is None and not mods and not presets:
        env_lib = setting(root, "AOE2_STUDIO_NATIVE_LIBRARY")
        if env_lib is not None:
            if not env_lib.strip():
                raise ValueError("AOE2_STUDIO_NATIVE_LIBRARY 不能为空")
            lib = env_lib
        env_mods = setting(root, "AOE2_STUDIO_NATIVE_MODULES")
        if env_mods is not None and env_mods.strip():
            mods = env_mods.strip()
        env_presets = setting(root, "AOE2_STUDIO_NATIVE_PRESETS")
        if env_presets is not None and env_presets.strip():
            presets = [part.strip() for part in env_presets.split(";") if part.strip()]
            if not presets:
                raise ValueError("AOE2_STUDIO_NATIVE_PRESETS 不能为空")
    return NativeHost.configure(lib, modules=mods, presets=presets or None, require_source_match=True)


async def serve(options, backend=None):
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
    app = application(profiles, options.data_dir, manual, library, backend=backend)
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
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--profiles", type=Path, help="parent directory of the verified live-v1 conversion")
    parser.add_argument("--wildlife", help="versioned wildlife release directory matching the verified rules")
    parser.add_argument("--ai-config", type=Path, help="trusted local script registry")
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--builtin-only", action="store_true", help="ignore the local script registry and imported packages")
    parser.add_argument("--native-library", help="trusted local absolute path to source-matched aoes_native library")
    parser.add_argument(
        "--native-modules",
        help="initial default backend combination from core,command,combat,research,economy,ai, 'all', or 'python'",
    )
    parser.add_argument(
        "--native-preset",
        action="append",
        help="repeatable admin-approved backend combination for Studio UI (e.g. core, core+combat, all, fast=core,combat)",
    )
    parser.add_argument("--no-native", action="store_true", help="ignore local native library configuration and use Python only")
    options = parser.parse_args()
    if options.builtin_only and options.ai_config:
        parser.error("choose --ai-config or --builtin-only")
    if options.no_native and (options.native_library or options.native_modules or options.native_preset):
        parser.error("cannot combine --no-native with native library options")
    if not 0 <= options.port <= 65535:
        parser.error("port must be 0..65535")
    try:
        if not options.builtin_only and options.ai_config is None:
            local = setting(Path.cwd(), "AOE2_STUDIO_AI")
            if local:
                options.ai_config = Path(local)
        backend = _native_host(options)
        asyncio.run(serve(options, backend=backend))
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        pass
    except ModuleNotFoundError as exc:
        if exc.name != "aiohttp":
            raise
        parser.error("Install the Studio extra first: python -m pip install .[studio]")


if __name__ == "__main__":
    main()
