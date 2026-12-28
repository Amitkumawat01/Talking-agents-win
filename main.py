"""Talking-Agents: two Gemini Live voice agents chatting in Hindi over a Zencastr call.

  python main.py setup                 Stage 1: open both Chrome profiles to log in manually
  python main.py join                  Stage 2: both profiles join ZENCASTR_ROOM_URL, cameras off
  python main.py selftest              Bridge check without Zencastr (local WebRTC loopback)
  python main.py tone-test             Stage 3: 440 Hz tone A -> B and B -> A through Zencastr
  python main.py agent-test            Stage 4: Aarav alone, two-way Hindi audio with Gemini Live
  python main.py duo-test              Stage 5: Aarav <-> Meera offline (no browser)
  python main.py run                   Full run (keeps Windows awake while it runs)
  python main.py ui                    Dashboard with Start/Stop, room URL, logins, durations
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from talking_agents.config import ROOT, load_config, require


def setup_console_utf8() -> None:
    """Windows consoles default to cp1252, which can't print Hindi transcripts: switch to UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def setup_logging(cfg: dict, verbose: bool) -> None:
    level = logging.DEBUG if verbose else getattr(logging, cfg["logging"]["level"].upper(), logging.INFO)
    log_file = ROOT / cfg["logging"]["file"]
    log_file.parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)-12s %(message)s", "%H:%M:%S")
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout), logging.FileHandler(log_file, encoding="utf-8")]
    for h in handlers:
        h.setFormatter(fmt)
    logging.basicConfig(level=level, handlers=handlers, force=True)
    for noisy in ("websockets", "httpx", "google_genai", "uvicorn.error", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", help="path to config.yaml")
    common.add_argument("--env", help="path to .env")
    common.add_argument("--channel", help="browser channel: chrome (default) or chromium")
    common.add_argument("--bridge-port", type=int)
    common.add_argument("--model", help="Gemini Live model id")
    common.add_argument("--headless", action="store_true", default=None, help="run Chrome headless (tests only)")
    common.add_argument("--no-keep-awake", action="store_true", help="allow Windows to sleep during the run")
    common.add_argument("-v", "--verbose", action="store_true")

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup", parents=[common], help="Stage 1: manual Zencastr login for both profiles")
    j = sub.add_parser("join", parents=[common], help="Stage 2: join the room with both profiles")
    j.add_argument("--hold", type=float, default=20, help="seconds to stay in the call (default 20)")
    st = sub.add_parser("selftest", parents=[common], help="audio bridge test without Zencastr")
    st.add_argument("--seconds", type=float, default=3)
    t = sub.add_parser("tone-test", parents=[common], help="Stage 3: 440 Hz tone through Zencastr")
    t.add_argument("--seconds", type=float, default=4)
    sub.add_parser("agent-test", parents=[common], help="Stage 4: Aarav alone with Gemini Live")
    d = sub.add_parser("duo-test", parents=[common], help="Stage 5: Aarav <-> Meera offline")
    d.add_argument("--seconds", type=float, default=60)

    r = sub.add_parser("run", parents=[common], help="run the recorded sessions")
    r.add_argument("--min-session", help="minimum session length (90, 45s, 10m, 1h30m)")
    r.add_argument("--max-session", help="maximum session length")
    r.add_argument("--total-duration", help="total run time; as many sessions as fit (0 = no limit)")
    r.add_argument("--gap-min", help="minimum idle gap between recordings")
    r.add_argument("--gap-max", help="maximum idle gap between recordings")
    r.add_argument("--max-sessions", type=int, help="optional cap on the number of sessions")
    r.add_argument("--sessions", type=int, help="legacy: run exactly N sessions (no total-duration limit)")
    r.add_argument("--min-duration", help="legacy: fixed session length (sets min = max)")
    r.add_argument("--silence-step", type=float, help="silence recovery step in seconds (default 8)")
    r.add_argument("--dashboard-port", type=int)
    r.add_argument("--mute", action="store_true", help="start with the dashboard audio monitor muted")
    r.add_argument("--no-record", action="store_true", help="don't press Zencastr's Record button")

    u = sub.add_parser("ui", parents=[common], help="dashboard-driven mode (Start/Stop in the browser)")
    u.add_argument("--dashboard-port", type=int)
    u.add_argument("--mute", action="store_true", help="start with the audio monitor muted")
    u.add_argument("--no-open", action="store_true", help="don't open the dashboard in your browser")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cli = {
        ("browser", "channel"): args.channel,
        ("browser", "headless"): args.headless,
        ("ports", "bridge"): args.bridge_port,
        ("gemini", "model"): args.model,
        ("session", "min_session_s"): getattr(args, "min_session", None) or getattr(args, "min_duration", None),
        ("session", "max_session_s"): getattr(args, "max_session", None) or getattr(args, "min_duration", None),
        ("session", "total_duration_s"): getattr(args, "total_duration", None)
        if getattr(args, "sessions", None) is None else 0,
        ("session", "gap_min_s"): getattr(args, "gap_min", None),
        ("session", "gap_max_s"): getattr(args, "gap_max", None),
        ("session", "max_sessions"): getattr(args, "max_sessions", None) or getattr(args, "sessions", None),
        ("silence", "step_s"): getattr(args, "silence_step", None),
        ("ports", "dashboard"): getattr(args, "dashboard_port", None),
    }
    cfg = load_config(args.config, args.env, cli)
    setup_console_utf8()
    setup_logging(cfg, args.verbose)
    if args.cmd in ("run", "ui", "join", "tone-test", "duo-test") and not args.no_keep_awake:
        from talking_agents import keepawake
        keepawake.enable()

    from talking_agents import stages

    try:
        if args.cmd == "setup":
            asyncio.run(stages.setup(cfg))
            return 0
        if args.cmd == "join":
            require(cfg, room=True)
            return 0 if asyncio.run(stages.join(cfg, args.hold)) else 1
        if args.cmd == "selftest":
            return 0 if asyncio.run(stages.selftest(cfg, args.seconds)) else 1
        if args.cmd == "tone-test":
            require(cfg, room=True)
            return 0 if asyncio.run(stages.tone_test(cfg, args.seconds)) else 1
        if args.cmd == "agent-test":
            require(cfg, keys=("agent_a",))
            return 0 if asyncio.run(stages.agent_test(cfg)) else 1
        if args.cmd == "duo-test":
            require(cfg, keys=("agent_a", "agent_b"))
            return 0 if asyncio.run(stages.duo_test(cfg, args.seconds)) else 1
        if args.cmd == "run":
            require(cfg, room=True, keys=("agent_a", "agent_b"))
            from talking_agents.orchestrator import Orchestrator
            record = cfg["session"]["record"] and not args.no_record
            orch = Orchestrator(cfg, record=record, muted=args.mute)
            asyncio.run(orch.run())
            return 0
        if args.cmd == "ui":
            from talking_agents.controller import Controller
            asyncio.run(Controller(cfg, muted=args.mute).serve_forever(open_browser=not args.no_open))
            return 0
    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130
    return 1


if __name__ == "__main__":
    sys.exit(main())
