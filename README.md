# Talking-Agents for Windows 11

Two Gemini Live voice agents chat in everyday Hinglish over a **Zencastr** call, and Zencastr's own Record button captures each session.

- Every session pairs two random personas from a built-in catalog of 28: student, teacher, IT worker, SDE, AI engineer, doctor, lawyer, scientist, physicist, philosopher and more.
- Each session picks a random topic from about 125.
- Sessions get random lengths between your min and max, and as many fit as your total duration allows, with random idle gaps between recordings.
- Several Gemini API keys are rotated. When a key runs out of free quota, the next session uses another one.

```
 Gemini Live (agent A)                                     Gemini Live (agent B)
   ▲ 16 kHz in │ 24 kHz out                                   24 kHz out │ ▲ 16 kHz in
   │           ▼                                                         ▼ │
 ┌───────────────────────── Python (asyncio) ─────────────────────────────────┐
 │ orchestrator · silence recovery · dashboard :8000 · audio bridge :8765      │
 └──────────▲──────────────┬──────────────────────────────┬──────────▲─────────┘
     local WebSocket       │                              │   local WebSocket
 ┌──────────┴──────────────▼──────┐            ┌──────────▼──────────┴──────────┐
 │ Chrome profile A (host)        │  Zencastr  │ Chrome profile B (guest)       │
 │ virtual mic ← Web Audio        │◄──WebRTC──►│ virtual mic ← Web Audio        │
 │ remote tracks → 16 kHz PCM     │            │ remote tracks → 16 kHz PCM     │
 └────────────────────────────────┘            └────────────────────────────────┘
```

There are no virtual audio drivers (no VB-Cable or Voicemeeter) and nothing goes through your speakers or microphone. A script injected into Chrome replaces the microphone with a Web Audio stream and taps the incoming call audio.

---

## 1. Requirements

| What | Notes |
|---|---|
| Windows 11 | 8 GB RAM is enough. |
| **Python 3.12** (3.10+ works) | Get it from https://www.python.org/downloads/windows/. In the installer, **tick "Add python.exe to PATH"**. Don't use the Microsoft Store "python" shortcut. |
| **Google Chrome** | The normal install from https://www.google.com/chrome/. The app drives your real Chrome with two separate profiles; your everyday Chrome profile is not touched. |
| Git (optional) | https://git-scm.com/download/win. Use it to clone, or download the repo as a ZIP instead. |
| Gemini API keys | Free keys from https://aistudio.google.com/apikey. 8–10 keys from **different Google Cloud projects** work best. |
| Zencastr | Two accounts: the **host** (owner of the studio) and a **guest**. Create the studio once and copy its link. |

## 2. Install (once)

Open **Command Prompt** or **PowerShell**:

```bat
cd %USERPROFILE%
git clone https://github.com/Amitkumawat01/Talking-agents-win.git
cd Talking-agents-win
install.bat
```

`install.bat` does the following:
- checks your Python
- creates a virtual environment in `.venv`
- installs the requirements
- creates `.env` from `.env.example`

> Keep the project **outside OneDrive-synced folders** (such as a synced `Documents` or `Desktop`). OneDrive locks Chrome profile files while syncing. `%USERPROFILE%\Talking-agents-win` or `C:\Talking-agents-win` are good places.

## 3. Configure `.env`

```bat
notepad .env
```

```ini
GEMINI_API_KEYS=key1,key2,key3,key4,key5,key6,key7,key8
ZENCASTR_ROOM_URL=https://zencastr.com/...
```

- `ZENCASTR_ROOM_URL` is your studio link. You can also enter it in the UI.
- Keys can also be listed one per line as `GEMINI_API_KEY_1=...`, `GEMINI_API_KEY_2=...`. The older `GEMINI_API_KEY_A` / `_B` also work. All of them are pooled and duplicates are ignored.
- Optional defaults (the UI and CLI override these): `MIN_SESSION_DURATION=10m`, `MAX_SESSION_DURATION=15m`, `TOTAL_DURATION=2h`, `GAP_MIN=30s`, `GAP_MAX=2m`, `MAX_SESSIONS=0`.
- Durations accept `90` (seconds), `45s`, `10m`, `2h` or `1h30m`.

Everything else (silence timings, ports, voices, Chrome flags, Zencastr button selectors) is in `config.yaml`.

## 4. Run: the dashboard (recommended)

```bat
run.bat
```

This starts the dashboard at **http://localhost:8000** and opens it in your browser. From PowerShell you can also use `.\run.ps1`.

1. Click **Login host (Profile A)** and log in to Zencastr with the **host** account in the Chrome window that opens.
2. Click **Login guest (Profile B)** and log in with the **guest** account. Logins are saved in `profiles\`, so you only do this once.
3. Check the **Zencastr room URL**.
4. Set:
   - **Min / Max session** (minutes): each session gets a random length in this range.
   - **Total duration** (minutes): the app runs as many sessions as fit. 0 means run until you press Stop.
   - **Gap min / max** (seconds): a random idle gap between recordings.
   - **Max sessions**: an optional cap.
5. Press **Start**. The login windows close, both profiles open side by side and join the studio, and the sessions run.
6. **Stop** asks for confirmation, then shuts down gracefully: the conversation ends, the recording is stopped, the upload finishes, both profiles leave the call, and Chrome closes. You can press Start again afterwards.

The dashboard shows:
- session time against the planned length
- run time against the total
- sessions done
- time until the next session
- the personas and the topic
- the active speaker and the silence state
- the connections, and which API key each agent uses
- the status of every API key
- the latest spoken lines

**Unmute monitor** plays both agents through your speakers. Click the page once if no sound starts. Chrome itself is muted, so you only hear the monitor.

While the app runs it **keeps Windows awake** (no sleep, display stays on). When it exits, Windows goes back to normal. On a laptop, plug in the power, and if you close the lid, set *Control Panel → Hardware and Sound → Power Options → Choose what closing the lid does → Do nothing*.

## 5. Run: command line (optional)

```bat
run.bat run --min-session 10m --max-session 15m --total-duration 2h --gap-min 30s --gap-max 2m
run.bat run --total-duration 0 --max-sessions 5 --mute
run.bat run --help
```

Ctrl+C stops gracefully (stops the recording and waits for the upload first). The dashboard at http://localhost:8000 shows live status in this mode too, but without the Start/Stop controls.

## 6. Build and verify step by step

Do this once on a new PC, in order. Each step prints `PASS` or tells you what to fix.

| Step | Command | Pass looks like |
|---|---|---|
| 1. Profiles | `run.bat setup` | Two Chrome windows open. Log in: **left = host**, right = guest. Then press Enter. (The UI login buttons do the same.) |
| 2. Bridge | `run.bat selftest` | Checks the virtual mic and WebRTC capture in your Chrome without Zencastr: `PASS`. |
| 3. Join | `run.bat join` | Host joins, then guest joins, cameras off: `PASS: both profiles joined`. |
| 4. Audio through Zencastr | `run.bat tone-test` | A 440 Hz tone goes host → guest and guest → host: `PASS` both ways. WAVs are saved in `out\`. |
| 5. One agent | `run.bat agent-test` | Gemini answers in Hindi to text, then to audio. Play the files with `start "" out\agent_test_1_text_in.wav`. |
| 6. Two agents | `run.bat duo-test --seconds 60` | Both agents talk without a browser. Prints their lines and the overlap %. Saves `out\duo_test.wav`. |
| 7. In the call, no recording | `run.bat run --no-record --total-duration 0 --max-sessions 1 --min-session 2m --max-session 2m` | You hear them on the dashboard. |
| 8. Short real trial | `run.bat run --total-duration 0 --max-sessions 1 --min-session 5m --max-session 5m` | Recording starts after both are in, stops, and the upload finishes. |

## 7. Automated tests

Unit tests take a few seconds and need no keys, Chrome or Zencastr:

```bat
.venv\Scripts\python -m pytest -q
```

The end-to-end tests take about 4 minutes. They use real Chromium with a fake Zencastr studio and fake agents, and check:
- recording waits for the guest
- session lengths, gaps and the total
- key exhaustion mid-session
- the early-bye guard
- UI Start, Stop and Login

```bat
install.bat --with-test-browser
```

Then, in **cmd**:

```bat
set RUN_INTEGRATION=1
.venv\Scripts\python -m pytest -q tests\test_integration.py
```

or in **PowerShell**:

```powershell
$env:RUN_INTEGRATION = "1"
.venv\Scripts\python -m pytest -q tests\test_integration.py
```

To run them with your installed Chrome instead of Chromium, also set `TA_TEST_CHANNEL=chrome`.

## 8. How a session works

1. Pick a random length between min and max (the last session shrinks to fit the total), a random topic, and two random personas with gender-matched voices.
2. **Wait until both participants are really in the call:**
   - both pages have joined
   - WebRTC is connected
   - each side receives the other's audio
   - each window shows the other's Zencastr display name (if no names are found, this falls back to the audio check after 60 s)

   Then wait **10 more seconds** before recording (`record_delay_after_join_s`).
3. Take two working API keys and start fresh Gemini sessions.
4. Press **Record** in the host window. The first persona opens the conversation.
5. Talk for the planned length. **Goodbyes are only allowed in the final wrap-up**: if an agent says bye early, the other one is told to pull them back with a new question.
6. Press **Stop recording** and wait until Zencastr's upload indicator is gone.
7. Idle for a random gap, then start the next session if one still fits.

**Silence recovery:**
- 8 s of silence: the agent whose turn it is asks a follow-up question.
- 16 s: that agent switches topic.
- 24 s: that agent's Gemini session is reconnected.

**Auto-rejoin:** a crashed or closed page, failed WebRTC, or a lost audio bridge makes that profile rejoin the room. If the host rejoins mid-session, it presses Record again.

## 9. Gemini free tier and API keys

- The model is `gemini-live-1` (free tier), set as `gemini.model` in `config.yaml`. Check https://ai.google.dev/gemini-api/docs/rate-limits for current limits. At the time of writing they were about **5 RPM, 20 requests/day and 5 concurrent sessions per project**, and every connect and reconnect counts.
- Each session uses the two least-recently-used working keys.
- A 429 / quota error **during a recording** ends that session early: the recording is stopped and uploaded, and the next session uses other keys.
- An exhausted key is parked until the daily reset (midnight US Pacific), or for 15 minutes on a per-minute limit. If a key fails while connecting, before recording starts, it is swapped immediately.
- When every key is used up, the run ends cleanly.
- Parked keys are remembered across restarts in `.state\keys.json`, which stores hashed ids only and never the keys.
- The app never switches to a paid model or tier.

## 10. Troubleshooting (Windows 11)

- **`'python' is not recognized` / the Microsoft Store opens.** Install Python from python.org with "Add python.exe to PATH" ticked. Then turn off *Settings → Apps → Advanced app settings → App execution aliases → python.exe / python3.exe*. Open a new terminal and run `install.bat` again.
- **`run.ps1 cannot be loaded because running scripts is disabled`.** Use `run.bat`, or allow local scripts once: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.
- **Chrome is not found** (Playwright error about channel "chrome"). Install Google Chrome normally, then open a new terminal.
- **"Profile in use" / Chrome opens and closes immediately.** A Chrome window from `profiles\agent_a` or `profiles\agent_b` is still open, maybe a login window. Close it, or end a leftover `chrome.exe` that uses that profile in Task Manager. Your normal Chrome can stay open.
- **Recording doesn't start ("Waiting for both participants…").** The guest isn't fully inside the studio, or no audio arrives. Look at both windows. The names checked are `browser.display_names` in `config.yaml`: the profiles' Zencastr names, not the random persona names.
- **"Record button not found" / join not confirmed.** Zencastr changed its UI. Screenshots are saved in `logs\`. In the Chrome window, right-click the button and choose *Inspect*, then add a selector under `zencastr:` in `config.yaml` (Playwright syntax, e.g. `role=button[name=/record/i]`). You can also click Join yourself; everything else keeps working.
- **The agents can't hear each other.** Run `run.bat tone-test`. Make sure both are in the same studio and neither is muted in Zencastr.
- **Windows Firewall prompt.** The app only listens on `127.0.0.1` (this PC). If Windows asks anyway, *Private networks* is enough.
- **Port 8000 or 8765 in use.** Use `run.bat ui --dashboard-port 8010 --bridge-port 8775`, or change `ports:` in `config.yaml`.
- **The PC slept anyway.** Keep-awake only works while the app runs. Check that `--no-keep-awake` wasn't passed, plug in the power, and set the lid action as described in section 4.
- **Hindi text looks garbled in the console.** The app switches its output to UTF-8. Use *Windows Terminal* (the default on Windows 11). The log file `logs\talking_agents.log` is always UTF-8.
- **`.env` keys not found.** The file must be named exactly `.env`, not `.env.txt`. In Notepad choose *Save as type: All files*. UTF-8 with or without BOM both work.
- **No dashboard audio.** Click the page once (browser autoplay rule) and check that the button reads *Mute monitor*, which means the monitor is on.
- **Pages load very slowly.** Exclude the project folder from antivirus real-time scanning.
- **Logs.** `logs\talking_agents.log`. Add `-v` to any command for debug output.

## Project layout

```
install.bat                 one-time setup (venv + requirements + .env)
run.bat, run.ps1            run (default: dashboard UI) or any main.py command
main.py                     CLI: setup / join / selftest / tone-test / agent-test / duo-test / run / ui
config.yaml, .env.example   settings
talking_agents/
  inject.js                 virtual mic + WebRTC capture + WebSocket (runs inside Zencastr)
  bridge.py                 local WebSocket server for audio and page events
  browser.py                Playwright Chrome profiles, join / record / leave, auto-rejoin
  gemini_agent.py           Gemini Live session, resumption, backoff, anti-echo
  orchestrator.py           sessions, presence gate, silence recovery, key rotation, wiring
  controller.py             UI mode: Start / Stop / Login / settings
  planner.py                session lengths, gaps, total duration
  keys.py                   API key pool, quota tracking
  personas.py, catalog.py   28 personas, ~125 topics, prompts, goodbye detection
  keepawake.py              keeps Windows awake during a run
  silence.py, backoff.py    silence state machine, exponential backoff
  dashboard.py, static/     dashboard + audio monitor
  stages.py                 step-by-step test commands
tests/                      pytest (unit + end-to-end with a fake Zencastr)
```
