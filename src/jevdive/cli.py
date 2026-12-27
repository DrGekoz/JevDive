"""Command line entry point.

    jevdive run "task"   run one task from the terminal
    jevdive engine       serve the desktop app (desktop/) over stdin and stdout
    jevdive init         write a default config file
    jevdive doctor       check that everything JevDive needs works
    jevdive judge        answer bounded questions from one JSON object on stdin
    jevdive gate         judge a proposed action from one JSON object on stdin
    jevdive skill        print a skill that ships inside JevDive
"""

from __future__ import annotations

import argparse
import json
import sys

from jevdive import __version__
from jevdive.bridges import BACKENDS
from jevdive.config import FREE_TIER_HINT, PRESETS, config_file, load_config, save_config


def _cmd_run(args) -> int:
    from jevdive.actions import Executor
    from jevdive.agent import Agent
    from jevdive.elements import make_reader
    from jevdive.llm import make_client
    from jevdive.screen import capture, enable_dpi_awareness
    from jevdive.tools import ToolBox

    from jevdive.logs import setup_logging

    enable_dpi_awareness()
    setup_logging()
    cfg = load_config()
    _, model, _ = cfg.resolve()

    def on_event(kind: str, text: str) -> None:
        if kind != "answer":
            print(f"  [{kind}] {text}", file=sys.stderr)

    def confirm(desc: str) -> bool:
        if args.yes:
            return True
        return input(f"Allow {desc}? [y/N] ").strip().lower() in ("y", "yes")

    toolbox = ToolBox(Executor(cfg.mouse_speed),
                      capture=lambda: capture(cfg.screenshot_max_width, cfg.grid and not toolbox.relative),
                      reader=make_reader())
    toolbox.relative = cfg.relative_coordinates()
    agent = Agent(
        make_client(cfg),
        model,
        toolbox,
        max_steps=cfg.max_steps,
        keep_screenshots=cfg.keep_screenshots,
        settle_seconds=cfg.settle_seconds,
        confirm=confirm,
        confirm_all=cfg.confirm_all_actions,
        on_event=on_event,
    )
    try:
        print(agent.run(" ".join(args.task), look=not args.no_look))
    except KeyboardInterrupt:
        print("Stopped.")
        return 130
    return 0


def _cmd_init(args) -> int:
    cfg = load_config()
    if args.provider:
        cfg.provider = args.provider
    if args.model:
        cfg.model = args.model
    if args.base_url:
        cfg.base_url = args.base_url
    path = save_config(cfg)
    try:
        base, model, _ = cfg.resolve()
    except ValueError as e:
        print(f"Wrote {path}\n{e}")
        return 1
    print(f"Wrote {path}")
    if cfg.provider in BACKENDS:
        backend = BACKENDS[cfg.provider]
        print(f"Provider: {cfg.provider}  Model: {model or 'its own default'}")
        print(f"No API key needed. Install {backend.exe} and sign in once: {backend.sign_in}")
        return 0
    print(f"Provider: {cfg.provider}  Model: {model}  Endpoint: {base}")
    if cfg.provider not in PRESETS:
        print("If your endpoint needs a key, set JEVDIVE_API_KEY or save the key in Settings.")
    elif env := PRESETS[cfg.provider][2]:  # None: a local server, which needs no key
        print(f"Set your API key in the {env} environment variable (or JEVDIVE_API_KEY).")
    if hint := FREE_TIER_HINT.get(cfg.provider):
        print(f"No key yet? There is a {hint}.")
    return 0


def _uses_local_models(cfg) -> bool:
    """True when this config runs models on this computer (so the GPU is required)."""
    if cfg.provider == "magnitude":
        return True
    if cfg.decision_provider in ("kev", "openjev"):
        base = (cfg.decision_base_url or "").strip().lower()
        return not base or "127.0.0.1" in base or "localhost" in base
    return False


def _cmd_doctor(args) -> int:
    ok = True

    def check(label: str, fn) -> None:
        nonlocal ok
        try:
            detail = fn()
            print(f"  ok    {label}{f'  ({detail})' if detail else ''}")
        except Exception as e:
            ok = False
            print(f"  FAIL  {label}: {type(e).__name__}: {e}")

    cfg = load_config()
    try:
        base, model, key = cfg.resolve()
    except ValueError as e:
        print(f"FAIL  config: {e}")
        return 1
    print(f"JevDive {__version__}  |  config: {config_file()}")
    backend = BACKENDS.get(cfg.provider)
    if backend:
        print(f"Provider {cfg.provider} | model {model or 'its own default'} | {backend.label}")
    else:
        print(f"Provider {cfg.provider} | model {model} | {base}")

    def screen():
        from jevdive.screen import capture, enable_dpi_awareness

        enable_dpi_awareness()
        s = capture(cfg.screenshot_max_width, cfg.grid)
        return f"{s.width}x{s.height}, scale {s.scale:.2f}"

    def gui():
        import pyautogui

        return f"screen {pyautogui.size()[0]}x{pyautogui.size()[1]}"

    def api_key():
        # a custom provider is the user's own endpoint: it may not need a key
        if key == "not-needed" and cfg.provider in PRESETS and cfg.provider not in ("ollama", "lmstudio"):
            raise RuntimeError("no API key found; see `jevdive init`")
        return "found"

    def plan_cli():
        path = backend.path()
        if path is None:
            raise RuntimeError(f"{backend.exe} is not installed; install it, then sign in: {backend.sign_in}")
        return path

    def voice_check():
        from jevdive import voice

        return "available" if voice.available() else 'not installed (pip install "jevdive[voice]")'

    def gpu_check():
        from jevdive import gpu as gpu_mod

        state = gpu_mod.status()
        if not state.available:
            raise gpu_mod.GpuError(state.reason or "the GPU is not usable")
        return gpu_mod.describe(state)

    def magnitude_check():
        from jevdive import magnitude

        state = magnitude.status()
        if not state.running:
            raise magnitude.MagnitudeError(magnitude.describe(state))
        return magnitude.describe(state)

    def local_model_files():
        from pathlib import Path

        from jevdive import gguf as gguf_mod
        from jevdive.setup import data_dir

        directory = Path(cfg.kev_models_dir) if cfg.kev_models_dir else (data_dir() / "models" / "kev")
        if not directory.is_dir():
            return "nothing downloaded yet"
        files = sorted(directory.glob("*.gguf"))
        if not files:
            return "nothing downloaded yet"
        broken = []
        for path in files:
            info = gguf_mod.check_file(path)
            if not info.ok:  # a resumed download left short reads as "failed to load model" later on
                broken.append(gguf_mod.describe(info))
        if broken:
            raise RuntimeError("; ".join(broken))
        return f"{len(files)} GGUF file(s) complete"

    if _uses_local_models(cfg):
        check("GPU (local models run on CUDA only)", gpu_check)
    else:
        from jevdive import gpu as gpu_mod

        print(f"  info  GPU (only needed for local models): {gpu_mod.describe()}")
    check("local model files", local_model_files)
    if cfg.provider == "magnitude":
        check("Magnitude (local LLM engine)", magnitude_check)
    check("screen capture", screen)
    check("mouse and keyboard", gui)
    if backend:
        check(f"{backend.exe} command", plan_cli)
    else:
        check("API key", api_key)
    check("voice input", voice_check)

    if args.ping:

        def ping():
            from jevdive.llm import make_client

            client = make_client(cfg)
            try:
                r = client.chat.completions.create(
                    model=model, messages=[{"role": "user", "content": "Reply with: pong"}], max_tokens=5
                )
            finally:
                getattr(client, "close", lambda: None)()  # the ChatGPT plan starts a server
            text = (r.choices[0].message.content or "").strip()
            if backend and not text:  # OpenCode exits with 0 and prints nothing when its sign-in has expired
                raise RuntimeError(f"{backend.exe} sent an empty reply; run `{backend.exe}` in a terminal to see why")
            return text

        check("model responds", ping)
    return 0 if ok else 1


def _cmd_gpu(_args) -> int:
    from jevdive import gpu as gpu_mod

    state = gpu_mod.status()
    print(gpu_mod.describe(state))
    print(f"  requested device: {state.requested}   cpu fallback: {'on' if state.cpu_fallback else 'off'}")
    print(f"  gpu:              {state.gpu.name + f', {state.gpu.vram_mb} MB, driver {state.gpu.driver}' if state.gpu else 'none'}")
    print(f"  llama-server:     {state.llama_server or 'not installed'}")
    print(f"  cuda build:       {'yes' if state.llama_cuda_build else 'no'}")
    print(f"  devices:          {', '.join(state.llama_devices) or 'none'}")
    if state.reason:
        print(f"  problem:          {state.reason}")
    return 0 if state.available else 1


def _cmd_magnitude(args) -> int:
    from jevdive import magnitude

    action = args.action or "status"
    port = args.port or magnitude.ENGINE_PORT
    try:
        if action == "status":
            print(magnitude.describe(magnitude.status(port)))
            return 0
        if action == "start":
            status, _proc = magnitude.ensure_engine(port)
            print(f"engine {status} on port {port} ({magnitude.engine_kind(magnitude.health(port))})")
            return 0
        if action == "stop":
            stopped = magnitude.stop_service(port)
            print(f"engine stopped on port {port}" if stopped else f"no engine was listening on port {port}")
            return 0
        if action == "models":
            rows = magnitude.local_models(port)
            if not rows:
                print("no models installed yet: `jevdive magnitude explore` lists what the engine can run here")
            for m in rows:
                state = (m.get("state") or {}).get("_tag") or "?"
                drafter = "drafter pending" if m.get("drafterPending") else ("drafter withheld" if m.get("drafterWithheld") else "")
                size = m.get("sizeBytes") or 0
                extra = f" {size / 1e9:.2f} GB" if size else ""
                print(f"{m['modelId']}  {state}{extra}  {drafter}".rstrip())
            return 0
        if action in ("explore", "recommend"):
            rows = magnitude.explore(port)
            rows.sort(key=lambda m: ((m.get("quant") or {}).get("downloadBytes") or 0))
            for m in rows:
                quant = m.get("quant") or {}
                drafter = (m.get("drafter") or {}).get("method") if isinstance(m.get("drafter"), dict) else None
                method = (drafter or {}).get("_tag") if isinstance(drafter, dict) else "none"
                size = (quant.get("downloadBytes") or 0) / 1e9
                print(f"{m['id']}  {m.get('displayName', '')} {m.get('variantLabel', '')}  {size:.2f} GB  drafter {method or 'none'}")
            return 0
        if action == "pull":
            if not args.model:
                raise ValueError("usage: jevdive magnitude pull <model-id>")
            last = [""]

            def show(download: dict) -> None:
                line = magnitude.download_summary(download)
                if line != last[0]:
                    last[0] = line
                    print("  " + line, flush=True)

            magnitude.pull(args.model, drafter=args.drafter or "auto", port=port, progress=show)
            print(f"installed {args.model}")
            return 0
        if action == "drafter":
            if not args.model or not args.drafter:
                raise ValueError("usage: jevdive magnitude drafter <model-id> <auto|none>")
            magnitude.set_drafter(args.model, args.drafter, port=port)
            print(f"{args.model}: drafter {args.drafter}")
            return 0
        raise ValueError(f"unknown magnitude action {action!r}")
    except magnitude.MagnitudeError as e:
        print(f"jevdive: {e}", file=sys.stderr)
        return 1


def _cmd_setup(args) -> int:
    from jevdive.setup import Setup

    setup = Setup()
    action = args.action or "status"
    if action == "status":
        state = setup.status()
        print(f"JevDive's environment: {state['root']}  ({_size(state['total_bytes'])})")
        for row in state["components"]:
            mark = row["state"].ljust(10)
            version = f" {row['version']}" if row["version"] else ""
            size = f"{_size(row['disk_bytes']):>9}" if row["kind"] != "later" else "        -"
            line = f"  {mark} {row['label']}{version}  {size}"
            if row["state"] == "error":
                line += f"  {row['error']}"
            elif row["kind"] == "later":
                line += f"  {row['what']}"
            print(line)
        return 0 if state["ready"] else 1

    if action == "install":
        last: dict[str, int] = {}

        def show(event: dict) -> None:
            cid = event.get("id", "")
            state = event.get("state", "")
            total = event.get("total") or 0
            done = event.get("done") or 0
            if state == "downloading" and total:
                percent = done * 100 // total
                if percent >= last.get(cid, -10) + 5:
                    last[cid] = percent
                    print(f"  {cid}: {percent}%  ({_size(done)} of {_size(total)})", flush=True)
            elif state == "error":
                print(f"  {cid}: FAILED  {event.get('text', '')}", flush=True)
            elif state in ("verifying", "extracting", "installing", "done"):
                print(f"  {cid}: {state}  {event.get('text', '')}".rstrip(), flush=True)

        results = setup.install(args.ids or None, show)
        failed = [r for r in results if not r.get("ok")]
        print("Done." if not failed else f"{len(failed)} failed.")
        return 0 if not failed else 1

    print(f"jevdive setup: unknown action {action!r} (use status or install)", file=sys.stderr)
    return 2


def _size(count: int) -> str:
    value = float(count)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def _cmd_decide(args) -> int:
    """One closed-candidate decision task from the terminal."""
    from jevdive.decision import DecisionRunner, Driver

    cfg = load_config()
    if args.provider:
        cfg.decision_provider = args.provider
    if args.fallback:
        cfg.decision_fallback = args.fallback
    if args.base_url:
        cfg.decision_base_url = args.base_url
    if args.model:
        cfg.decision_model = args.model
    from jevdive import context as ctx
    from jevdive.decision import build_decision_model

    def switched(switch) -> None:
        print("  provider switched: " + " ".join(f"{k}={v}" for k, v in switch.to_wire().items()), file=sys.stderr)

    model = build_decision_model(cfg, on_switch=switched)

    window = args.window_id or ctx.foreground_handle() or 0
    pid = args.pid or ctx.window_process(window) or 0
    if not pid or not window:
        raise ValueError("No window to work on: pass --pid and --window-id, or focus the window first")

    def show(event: dict) -> None:
        if event.get("phase") in ("decided", "acting", "verified", "unverified", "low_confidence", "denied", "action_failed"):
            print("  ", " ".join(f"{k}={v}" for k, v in event.items() if k not in ("type", "probabilities", "ms")), file=sys.stderr)

    def confirm(text: str) -> bool:
        return args.yes or input(f"{text} [y/N] ").strip().lower() in ("y", "yes")

    with Driver() as driver:
        runner = DecisionRunner(driver, model, on_event=show, confirm=confirm, min_score=cfg.decision_min_score,
                                min_margin=cfg.decision_min_margin, max_steps=args.max_steps or cfg.decision_max_steps)
        result = runner.run(" ".join(args.goal), pid, window)
    print(f"{result.outcome}: {result.detail}")
    return 0 if result.outcome == "verified" else 1


def _cmd_engine(_args) -> int:
    from jevdive.engine import serve

    return serve()


def _cmd_jev(args) -> int:
    from jevdive import jevuse

    try:
        request = json.load(sys.stdin)
        if not isinstance(request, dict):
            raise ValueError("stdin must contain one JSON object")
        state = request.get("state", "" if args.command == "gate" else None)
        if not isinstance(state, (str, dict, list)):
            raise ValueError("state must be a string, object, or array")
        threshold = request.get("confidence_threshold")
        if args.command == "judge":
            questions = request.get("questions")
            if not isinstance(questions, list):
                raise ValueError("questions must be an array")
            model = request.get("model")
            if model is not None and not isinstance(model, str):
                raise ValueError("model must be a string")
            result = jevuse.judge(jevuse.backend_from_env(), state, questions, model, threshold)
            failed = any(verdict.get("reason") == "unreachable" for verdict in result["verdicts"])
        else:
            result = jevuse.gate(jevuse.backend_from_env(), request.get("action"), state, threshold)
            failed = result["reason"] == "unreachable"
        print(json.dumps(result, allow_nan=False))
    except (ValueError, OSError) as error:
        print(f"jevdive {args.command}: {jevuse.redact_secrets(str(error))}", file=sys.stderr)
        return 1
    return 1 if failed else 0


def _bundled_skills() -> "dict[str, object]":
    from pathlib import Path

    root = Path(__file__).resolve().parent / "data" / "skills"
    return {path.parent.name: path for path in sorted(root.glob("*/SKILL.md"))}


def _cmd_skill(args) -> int:
    """Print a skill that ships inside JevDive, so a fresh machine needs no other host."""
    skills = _bundled_skills()
    if not skills:
        print("jevdive: this build carries no bundled skills", file=sys.stderr)
        return 1
    if not args.name:
        print("\n".join(sorted(skills)))
        return 0
    path = skills.get(args.name)
    if path is None:
        print(f"jevdive: no bundled skill named {args.name!r} (have: {', '.join(sorted(skills))})", file=sys.stderr)
        return 1
    print(path.read_text(encoding="utf-8"))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jevdive", description="Tell your computer what to do.")
    parser.add_argument("--version", action="version", version=f"jevdive {__version__}")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("engine", help="serve the desktop shell over stdin/stdout (JSON lines)")

    p_run = sub.add_parser("run", help="run one task from the terminal")
    p_run.add_argument("task", nargs="+")
    p_run.add_argument("-y", "--yes", action="store_true", help="approve sensitive actions without asking")
    p_run.add_argument("--no-look", action="store_true", help="don't attach a screenshot to the first message")

    p_init = sub.add_parser("init", help="write a config file")
    p_init.add_argument("--provider", help="a preset from `jevdive doctor`/Settings, or any name for a custom provider")
    p_init.add_argument("--model")
    p_init.add_argument("--base-url", help="endpoint for a custom provider, e.g. https://api.example.com/v1")

    p_doc = sub.add_parser("doctor", help="check your setup")
    p_doc.add_argument("--ping", action="store_true", help="also send a tiny request to the model")

    p_decide = sub.add_parser("decide", help="run one decision-loop task on a window through cua-driver")
    p_decide.add_argument("goal", nargs="+")
    p_decide.add_argument("--provider", choices=["mock", "kev", "openjev", "drex", "typesafe"], help="decision provider (default: config)")
    p_decide.add_argument("--fallback", help="comma-separated providers tried in order when the primary fails")
    p_decide.add_argument("--base-url", help="System One endpoint, e.g. http://127.0.0.1:8010 for Kev")
    p_decide.add_argument("--model", help="model name sent to the endpoint (default kev)")
    p_decide.add_argument("--pid", type=int, help="target process id (default: the focused window)")
    p_decide.add_argument("--window-id", type=int, help="target window handle (default: the focused window)")
    p_decide.add_argument("--max-steps", type=int, default=0)
    p_decide.add_argument("-y", "--yes", action="store_true", help="approve risky actions without asking")

    sub.add_parser("gpu", help="check that local models run on the GPU (never the CPU)")

    p_mag = sub.add_parser("magnitude", help="the local LLM engine: status, models, recommendations, drafter")
    p_mag.add_argument("action", nargs="?", choices=["status", "models", "explore", "recommend", "pull", "drafter", "stop", "start"], default="status")
    p_mag.add_argument("--port", type=int, help="engine port (default 10101)")
    p_mag.add_argument("model", nargs="?", help="model id (drafter, load, stop)")
    p_mag.add_argument("drafter", nargs="?", help="auto (the engine's recommended drafter) or none")

    p_setup = sub.add_parser("setup", help="show or install JevDive's managed environment")
    p_setup.add_argument("action", nargs="?", choices=["status", "install"], default="status")
    p_setup.add_argument("ids", nargs="*", help="components to install (default: everything)")

    sub.add_parser("judge", help="judge a batch of questions from JSON stdin",
                   description="Read {state, questions, model?, confidence_threshold?} as one JSON object.",
                   epilog="Exit 0 for a valid result, 1 for usage or backend failure.")
    sub.add_parser("gate", help="judge one proposed action from JSON stdin",
                   description="Read {action, state?, confidence_threshold?} as one JSON object.",
                   epilog="Exit 0 for a valid result, 1 for usage or backend failure.")
    p_skill = sub.add_parser("skill", help="print a skill that ships inside JevDive")
    p_skill.add_argument("name", nargs="?", help="skill name (default: list them)")

    raw_args = sys.argv[1:] if argv is None else argv
    try:
        args = parser.parse_args(raw_args)
    except SystemExit as error:
        if error.code == 2 and raw_args and raw_args[0] in ("judge", "gate"):
            return 1
        raise
    handlers = {"run": _cmd_run, "init": _cmd_init, "doctor": _cmd_doctor, "engine": _cmd_engine,
                "setup": _cmd_setup, "decide": _cmd_decide, "gpu": _cmd_gpu, "magnitude": _cmd_magnitude,
                "judge": _cmd_jev, "gate": _cmd_jev, "skill": _cmd_skill}
    if args.command is None:  # the desktop app lives in desktop/ and starts the engine itself
        parser.print_help()
        return 0
    try:
        return handlers[args.command](args)
    except ValueError as e:  # configuration problems
        print(f"jevdive: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
