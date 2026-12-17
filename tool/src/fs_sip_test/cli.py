"""uv-managed CLI and Web Console entry point."""

import argparse
import json
import multiprocessing
import re
import signal
import time
from pathlib import Path

from rich.console import Console
from rich.table import Table

from .models import Action, ErrorCode, Profile, SafeError, Scenario, load_scenario, parse_json
from .process import Session, quiet_native
from .storage import generate_tone


def diagnostic_worker(connection):
    quiet_native()
    ep = None
    result = {"available": False, "code": "native_unavailable"}
    try:
        import pjsua2 as pj

        ep = pj.Endpoint()
        ep.libCreate()
        cfg = pj.EpConfig()
        cfg.uaConfig.threadCnt = 0
        cfg.uaConfig.mainThreadOnly = True
        cfg.logConfig.level = cfg.logConfig.consoleLevel = 0
        cfg.logConfig.msgLogging = False
        ep.libInit(cfg)
        codecs = [item.codecId for item in ep.codecEnum2()]
        methods = ("xfer", "xferReplaces", "sendDtmf", "getStreamStat", "setHold", "reinvite")
        compatible = all(hasattr(pj.Call, method) for method in methods)
        version = ep.libVersion().full
        if not re.fullmatch(r"[0-9][0-9A-Za-z.+_-]{0,40}", version):
            version = "unknown"
        result = {
            "available": compatible,
            "version": version,
            "pcmu": "PCMU/8000/1" in codecs,
            "pcma": "PCMA/8000/1" in codecs,
            "advanced_api": compatible,
        }
    except (ImportError, OSError):
        pass
    except Exception:
        result = {"available": False, "code": "native_error"}
    finally:
        if ep:
            try:
                ep.libDestroy()
            except Exception:
                result = {"available": False, "code": "native_error"}
        connection.send_bytes(json.dumps(result).encode())
        connection.close()


def diagnose():
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe()
    process = ctx.Process(target=diagnostic_worker, args=(child,), daemon=True)
    process.start()
    child.close()
    try:
        if parent.poll(10):
            result = json.loads(parent.recv_bytes(4096))
        else:
            result = {"available": False, "code": "timeout"}
    except (OSError, ValueError):
        result = {"available": False, "code": "native_error"}
    finally:
        process.join(1)
        if process.is_alive():
            process.terminate()
            process.join(1)
        if process.is_alive():
            process.kill()
            process.join(1)
        parent.close()
    return result


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's normal diagnostics echo unknown arguments, potentially secrets.
        self.exit(2, "Invalid arguments. Use --help.\n")


def parser():
    root = Parser(description="FreeSWITCH SIP Lab · CLI + Web Console")
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="Check PJSUA2 without SIP network traffic")
    check = commands.add_parser("check", help="Validate a scenario without secrets/native SIP")
    check.add_argument("scenario", type=Path)
    run = commands.add_parser("run", help="Run a JSON scenario")
    run.add_argument("scenario", type=Path)
    batch = commands.add_parser("batch", help="Run multiple scenarios concurrently")
    batch.add_argument("scenarios", type=Path, nargs="+")
    for command in ("register", "call", "answer"):
        quick = commands.add_parser(command, help=f"Run a bounded {command} smoke scenario")
        quick.add_argument("--profile", type=Path, required=True)
        quick.add_argument("--target-env", default="FS_SIP_TARGET")
        quick.add_argument("--duration", type=float, default=5.0)
    for command in (run, batch, *[commands.choices[n] for n in ("register", "call", "answer")]):
        command.add_argument("--output-dir", type=Path, default=Path(".local/runs"))
        command.add_argument("--media-dir", type=Path, default=Path("media"))
    tone = commands.add_parser("tone", help="Create synthetic PCM16 audio")
    tone.add_argument("--media-dir", type=Path, default=Path("media"))
    tone.add_argument("--silence", action="store_true")
    tone.add_argument("--duration", type=float, default=2.0)
    serve = commands.add_parser("serve", help="Start the authenticated loopback Web Console")
    serve.add_argument("--port", type=int, default=7010)
    serve.add_argument("--data-dir", type=Path, default=Path(".local"))
    serve.add_argument("--media-dir", type=Path, default=Path("media"))
    token = commands.add_parser("init-token", help="Create private Web Console token file")
    token.add_argument("--data-dir", type=Path, default=Path(".local"))
    return root


def quick_scenario(args):
    with args.profile.open("rb") as stream:
        profile = Profile.model_validate(parse_json(stream.read(262145)))
    steps = [Action(op="register")] if profile.registration_enabled else []
    if args.command == "call":
        steps += [
            Action(op="dial", target_env=args.target_env),
            Action(op="wait_state", state="established"),
            Action(op="wait_media"),
        ]
    elif args.command == "answer":
        profile.auto_answer = False
        steps += [
            Action(op="wait_state", state="incoming"),
            Action(op="answer"),
            Action(op="wait_state", state="established"),
            Action(op="wait_media"),
        ]
    steps.append(Action(op="wait", duration=args.duration))
    if args.command in ("call", "answer"):
        steps.append(Action(op="hangup"))
    if profile.registration_enabled:
        steps.append(Action(op="unregister"))
    return Scenario(profile=profile, steps=steps)


def run_scenarios(scenarios, output, media, console):
    sessions = []
    counts = {}
    interrupted = False
    old_term = signal.getsignal(signal.SIGTERM)

    def terminate(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    try:
        # Validate all environment and media prerequisites before starting the first endpoint.
        from .process import preflight

        for scenario in scenarios:
            preflight(scenario.profile, scenario, media)
        for scenario in scenarios:
            session = Session(scenario.profile, output, media, scenario, defer=True)
            sessions.append(session)
            counts[session.id] = 0
        ready_deadline = time.monotonic() + 15
        while True:
            for session in sessions:
                session.poll()
            if any(
                s.exit_code is not None or s.states["registration"] == "failed" for s in sessions
            ):
                raise SafeError(ErrorCode.REGISTRATION_REJECTED)
            if all(
                any(e.get("state") == "ready" for e in s.events)
                and (not s.profile.registration_enabled or s.states["registration"] == "registered")
                for s in sessions
            ):
                break
            if time.monotonic() >= ready_deadline:
                raise SafeError(ErrorCode.TIMEOUT)
            time.sleep(0.02)
        for session in sessions:
            session.start_scenario()
        while any(session.exit_code is None for session in sessions):
            for session in sessions:
                session.poll()
                for event in session.events[counts[session.id] :]:
                    label = " ".join(
                        str(event[k]) for k in ("type", "op", "state", "code") if k in event
                    )
                    console.print(
                        f"{session.id[:6]}  {event['time_ms']:>7}ms  {label}", markup=False
                    )
                counts[session.id] = len(session.events)
            time.sleep(0.03)
    except SafeError as exc:
        if not sessions:
            raise
        console.print(f"Startup failed: {exc.code.value}", markup=False)
        code = 3 if any(s.exit_code == 3 for s in sessions) else 1
        for session in sessions:
            session.stop(code)
    except KeyboardInterrupt:
        interrupted = True
    finally:
        signal.signal(signal.SIGTERM, old_term)
        for session in sessions:
            try:
                session.stop(130 if interrupted else 0)
            except KeyboardInterrupt:
                interrupted = True
                session.finish(130, False, ErrorCode.INTERRUPTED)
    table = Table(title="SIP test results")
    for name in ("Run", "Exit", "Cleanup"):
        table.add_column(name)
    for session in sessions:
        table.add_row(session.id, str(session.exit_code), str(session.cleanup))
    console.print(table)
    return 130 if interrupted else max((s.exit_code or 0 for s in sessions), default=1)


def main(argv=None):
    console = Console(highlight=False)
    args = parser().parse_args(argv)
    try:
        if args.command == "doctor":
            result = diagnose()
            console.print_json(data=result)
            return 0 if result.get("available") and result.get("pcmu") else 3
        if args.command == "check":
            scenario = load_scenario(args.scenario)
            console.print(f"Valid · {len(scenario.steps)} steps (offline)")
            return 0
        if args.command == "tone":
            generate_tone(args.media_dir, silent=args.silence, duration=args.duration)
            console.print("Synthetic WAV created.")
            return 0
        if args.command == "init-token":
            from .web import local_token

            local_token(args.data_dir)
            console.print("Private console token ready; read console.token locally to sign in.")
            return 0
        if args.command == "serve":
            if not 1024 <= args.port <= 65535:
                raise SafeError(ErrorCode.INVALID_CONFIG)
            import uvicorn

            from .web import create_app

            app = create_app(args.data_dir, args.media_dir, port=args.port)
            console.print(f"SIP Lab · http://127.0.0.1:{args.port}")
            console.print(
                "Sign in with the private console.token file; Ctrl+C stops all endpoints."
            )
            uvicorn.run(
                app, host="127.0.0.1", port=args.port, access_log=False, log_level="critical"
            )
            return 0
        if args.command == "run":
            scenarios = [load_scenario(args.scenario)]
        elif args.command == "batch":
            if len(args.scenarios) > 8:
                raise SafeError(ErrorCode.CAPACITY)
            scenarios = [load_scenario(path) for path in args.scenarios]
        else:
            scenarios = [quick_scenario(args)]
        return run_scenarios(scenarios, args.output_dir, args.media_dir, console)
    except SafeError as exc:
        console.print(f"Error: {exc.code.value}", markup=False)
        return 3 if exc.code == ErrorCode.NATIVE_UNAVAILABLE else 2
    except (OSError, ValueError):
        console.print("Error: invalid_config (see README for configuration and file permissions).")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
