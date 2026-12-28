"""Playwright + real Google Chrome: persistent profiles, Zencastr join/record/leave, auto-rejoin."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Awaitable, Callable

from playwright.async_api import BrowserContext, Locator, Page, Playwright, async_playwright

from .bridge import Bridge
from .config import ROOT

log = logging.getLogger("browser")
INJECT_JS = (Path(__file__).parent / "inject.js").read_text(encoding="utf-8")


def chrome_args(cfg: dict, index: int) -> list[str]:
    b = cfg["browser"]
    w, h = b["window_width"], b["window_height"]
    args = [
        f"--window-position={index * (w + 10)},0",
        f"--window-size={w},{h}",
        "--autoplay-policy=no-user-gesture-required",
        "--use-fake-ui-for-media-stream",          # never show the mic permission prompt
        # keep audio/timers running in background windows
        "--disable-renderer-backgrounding",
        "--disable-background-timer-throttling",
        "--disable-backgrounding-occluded-windows",
        # lightweight: skip features we don't need; allow ws://127.0.0.1 from https pages
        "--disable-features=Translate,MediaRouter,OptimizationHints,AutofillServerCommunication,"
        "LocalNetworkAccessChecks,BlockInsecurePrivateNetworkRequests,PrivateNetworkAccessRespectPreflightResults",
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-default-apps",
        "--no-first-run",
        "--no-default-browser-check",
        "--renderer-process-limit=4",
    ]
    if b.get("mute_browser_audio", True):
        args.append("--mute-audio")
    return args


def init_script(agent: str, bridge_port: int) -> str:
    conf = {"wsUrl": f"ws://127.0.0.1:{bridge_port}/ws/{agent}", "agent": agent,
            "outRate": 24000, "captureRate": 16000}
    return INJECT_JS.replace("__TA_CONFIG__", json.dumps(conf))


class Profile:
    def __init__(self, agent: str, cfg: dict, index: int, bridge: Bridge | None, is_host: bool):
        self.agent, self.cfg, self.index, self.bridge, self.is_host = agent, cfg, index, bridge, is_host
        self.name = cfg["agents"][agent]["name"]
        self.user_data_dir = cfg["agents"][agent]["profile_dir"]
        self.z = cfg["zencastr"]
        self.context: BrowserContext | None = None
        self.page: Page | None = None
        self.crashed = False
        self.joined = False
        self.recording = False
        self.rejoins = 0
        self.lock = asyncio.Lock()
        self._rtc_bad_since: float | None = None

    # ------------------------------------------------------------ lifecycle
    async def launch(self, pw: Playwright, inject: bool = True) -> None:
        Path(self.user_data_dir).mkdir(parents=True, exist_ok=True)
        channel = self.cfg["browser"]["channel"]
        self.context = await pw.chromium.launch_persistent_context(
            self.user_data_dir,
            channel=None if channel in ("chromium", "", None) else channel,
            headless=self.cfg["browser"].get("headless", False),
            args=chrome_args(self.cfg, self.index),
            ignore_default_args=["--enable-automation"],
            viewport=None,
            bypass_csp=True,                 # lets the page open ws://127.0.0.1 despite the site's CSP
            permissions=["microphone"],      # never camera
        )
        if inject and self.bridge is not None:
            await self.context.add_init_script(init_script(self.agent, self.cfg["ports"]["bridge"]))
        self.page = self.context.pages[0] if self.context.pages else await self.context.new_page()
        self._watch_page(self.page)
        log.info("%s: Chrome profile launched (%s)", self.name, self.user_data_dir)

    def _watch_page(self, page: Page) -> None:
        def on_crash(_p: Page) -> None:
            log.error("%s: page crashed", self.name)
            self.crashed = True
        page.on("crash", on_crash)

    async def close(self) -> None:
        if self.context:
            try:
                await self.context.close()
            except Exception:
                pass
        self.context = self.page = None

    def page_alive(self) -> bool:
        return self.page is not None and not self.page.is_closed() and not self.crashed

    # ------------------------------------------------------------ helpers
    async def _first_visible(self, selectors: list[str]) -> Locator | None:
        if not self.page_alive():
            return None
        for sel in selectors:
            try:
                loc = self.page.locator(sel).first
                if await loc.is_visible():
                    return loc
            except Exception:
                continue
        return None

    async def _wait_visible(self, selectors: list[str], timeout: float) -> Locator | None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            loc = await self._first_visible(selectors)
            if loc is not None:
                return loc
            await asyncio.sleep(0.5)
        return None

    async def _click(self, selectors: list[str], timeout: float = 0.0, what: str = "") -> bool:
        loc = await (self._wait_visible(selectors, timeout) if timeout else self._first_visible(selectors))
        if loc is None:
            return False
        try:
            await loc.click(timeout=5000)
            log.info("%s: clicked %s", self.name, what or selectors[0])
            return True
        except Exception as exc:
            log.debug("%s: click %s failed: %s", self.name, what, exc)
            return False

    async def screenshot(self, tag: str) -> None:
        if self.page_alive():
            path = ROOT / "logs" / f"{self.agent}_{tag}_{int(time.time())}.png"
            path.parent.mkdir(exist_ok=True)
            try:
                await self.page.screenshot(path=str(path))
                log.info("%s: screenshot saved to %s", self.name, path)
            except Exception:
                pass

    async def in_room(self) -> bool:
        return await self._first_visible(self.z["in_room"]) is not None

    # ------------------------------------------------------------ call flow
    async def join(self, room_url: str, timeout: float | None = None) -> bool:
        async with self.lock:
            return await self._join(room_url, timeout or self.cfg["browser"]["join_timeout_s"])

    async def _join(self, room_url: str, timeout: float) -> bool:
        if not self.page_alive():
            if self.page and not self.page.is_closed():
                try:
                    await self.page.close()
                except Exception:
                    pass
            self.page = await self.context.new_page()
            self._watch_page(self.page)
            self.crashed = False
        if self.bridge:
            self.bridge.reset_rtc(self.agent)
        self._rtc_bad_since = None
        self.joined = False
        log.info("%s: opening room %s", self.name, room_url)
        await self.page.goto(room_url, wait_until="domcontentloaded", timeout=60000)
        display = self.cfg["browser"]["display_names"].get(self.agent, self.name)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if await self.in_room():
                self.joined = True
                log.info("%s: in the room", self.name)
                return True
            name_box = await self._first_visible(self.z["name_input"])
            if name_box is not None:
                try:
                    if not (await name_box.input_value()).strip():
                        await name_box.fill(display)
                except Exception:
                    pass
            await self._click(self.z["camera_off_buttons"], what="camera off")
            await self._click(self.z["pre_join_buttons"], what="join")
            await asyncio.sleep(1.5)
        # Fallback: the mic was taken and WebRTC is up -> probably in, selectors just don't match.
        ch = self.bridge.channels[self.agent] if self.bridge else None
        if ch and ch.gum_called and ch.rtc_state() in ("connected", "connecting"):
            log.warning("%s: in-room button not found, but mic + WebRTC are active; assuming joined. "
                        "Update zencastr.in_room in config.yaml.", self.name)
            self.joined = True
            return True
        await self.screenshot("join_failed")
        log.error("%s: could not confirm joining within %.0fs. Click Join manually in the %s window, "
                  "or fix the zencastr selectors in config.yaml.", self.name, timeout, self.name)
        return False

    async def leave(self) -> None:
        async with self.lock:
            if not self.page_alive():
                return
            if await self._click(self.z["leave_buttons"], timeout=3, what="leave"):
                await self._click(self.z["leave_confirm"], timeout=3, what="leave confirm")
                await asyncio.sleep(1)
            self.joined = False

    # ------------------------------------------------------------ recording (host only)
    async def start_recording(self) -> bool:
        async with self.lock:
            if not await self._click(self.z["record_start"], timeout=15, what="Record"):
                await self.screenshot("record_button_missing")
                log.error("%s: Record button not found (update zencastr.record_start)", self.name)
                return False
            await self._click(self.z["record_start_confirm"], timeout=4, what="Record confirm")
            if await self._wait_visible(self.z["recording_active"], 20) is None:
                await self.screenshot("recording_not_confirmed")
                log.warning("%s: could not confirm recording started (zencastr.recording_active)", self.name)
            self.recording = True
            log.info("%s: Zencastr recording started", self.name)
            return True

    async def stop_recording(self) -> bool:
        async with self.lock:
            if not await self._click(self.z["record_stop"], timeout=10, what="Stop Recording"):
                await self.screenshot("stop_button_missing")
                log.error("%s: Stop Recording button not found (update zencastr.record_stop)", self.name)
                return False
            await self._click(self.z["record_stop_confirm"], timeout=4, what="Stop confirm")
            self.recording = False
            log.info("%s: Zencastr recording stopped", self.name)
            return True

    async def wait_upload(self) -> None:
        """Wait until no upload/sync indicator has been visible for 5 s (or timeout)."""
        timeout = self.z.get("upload_timeout_s", 900)
        start = time.monotonic()
        last_busy = start
        await asyncio.sleep(3)
        while time.monotonic() - start < timeout:
            if await self._first_visible(self.z["upload_in_progress"]) is not None:
                last_busy = time.monotonic()
            elif time.monotonic() - last_busy >= 5:
                log.info("%s: upload/sync finished (%.0fs)", self.name, time.monotonic() - start)
                return
            await asyncio.sleep(1)
        log.warning("%s: upload indicator still visible after %ss; continuing", self.name, timeout)

    # ------------------------------------------------------------ health
    def health_issue(self) -> str | None:
        """Return a reason to rejoin, or None if healthy. Only meaningful once joined."""
        if self.page is None or self.page.is_closed():
            return "page closed"
        if self.crashed:
            return "page crashed"
        if not self.joined or self.bridge is None:
            return None
        ch = self.bridge.channels[self.agent]
        now = time.monotonic()
        grace_bridge = self.cfg["browser"]["bridge_lost_grace_s"]
        if not ch.connected and ch.last_disconnect and now - ch.last_disconnect > grace_bridge:
            return "audio bridge lost"
        if ch.has_failed_rtc():
            self._rtc_bad_since = self._rtc_bad_since or now
            if now - self._rtc_bad_since > self.cfg["browser"]["ice_failure_grace_s"]:
                return f"WebRTC {ch.rtc_state()}"
        else:
            self._rtc_bad_since = None
        return None


RejoinHook = Callable[["Profile"], Awaitable[None]]


class BrowserManager:
    """Owns Playwright and both profiles. A = host (joins first, records), B = guest."""

    def __init__(self, cfg: dict, bridge: Bridge | None):
        self.cfg, self.bridge = cfg, bridge
        self.pw: Playwright | None = None
        self.a = Profile("agent_a", cfg, 0, bridge, is_host=True)
        self.b = Profile("agent_b", cfg, 1, bridge, is_host=False)
        self.on_rejoined: RejoinHook | None = None
        self._watchdog: asyncio.Task | None = None
        self._pw_cm = None

    @property
    def profiles(self) -> list[Profile]:
        return [self.a, self.b]

    async def start(self, inject: bool = True) -> None:
        self._pw_cm = async_playwright()
        self.pw = await self._pw_cm.__aenter__()
        await asyncio.gather(*(p.launch(self.pw, inject=inject) for p in self.profiles))

    async def join_both(self) -> bool:
        room = self.cfg["room_url"]
        ok_a = await self.a.join(room)
        if not ok_a:
            log.warning("Host did not confirm joining; continuing so Meera can still join.")
        ok_b = await self.b.join(room)
        return ok_a and ok_b

    def start_watchdog(self) -> None:
        self._watchdog = asyncio.create_task(self._watch())

    async def _watch(self) -> None:
        interval = self.cfg["browser"]["watchdog_interval_s"]
        while True:
            await asyncio.sleep(interval)
            for p in self.profiles:
                if p.lock.locked():
                    continue
                reason = p.health_issue()
                if reason:
                    p.rejoins += 1
                    log.warning("%s: %s -> rejoining room (rejoin #%d)", p.name, reason, p.rejoins)
                    try:
                        ok = await p.join(self.cfg["room_url"])
                        if ok and self.on_rejoined:
                            await self.on_rejoined(p)
                    except Exception as exc:
                        log.error("%s: rejoin failed: %s", p.name, exc)

    async def stop(self) -> None:
        if self._watchdog:
            self._watchdog.cancel()
        for p in self.profiles:
            await p.close()
        if self._pw_cm:
            try:
                await self._pw_cm.__aexit__(None, None, None)
            except Exception:
                pass
