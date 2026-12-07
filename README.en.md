# YiSheng (译声) · Real-time system-audio English→Chinese subtitles (Windows)

Capture whatever your PC is playing → transcribe English locally → translate to Chinese locally → a floating subtitle bar pinned to the bottom of the screen.

**Fully offline — no network, no API key, audio never leaves your machine.** Models ship in `models/`, ready to run after install.

## How to use

1. Double-click `run.bat`
2. Wait for the subtitle bar to appear and show "Listening" (first launch loads models, ~8–15 s)
3. Play English content: Douyin web, YouTube, Bilibili, local players — anything
4. Adjust or quit: press **`Alt + M`**, or click the "译" icon in the bottom-right

The subtitle bar auto-grows with content, so two lines of Chinese never get clipped. Mouse-pass-through by default — it won't block your player.

## First, look at the little volume bar (bottom-left)

There's a small cyan bar at the bottom-left of the subtitle bar. It's the **current captured audio level**, so you can tell at a glance whether it's actually hearing anything:

| What you see | Meaning | What to do |
|---|---|---|
| Bar jumps with speech | Captured, transcribing | Normal |
| Always a dim trough, no motion | Nothing captured at all | See "Subtitles don't match the video" below |
| Bar moves but no subtitles | Captured, but judged as music/noise | Normal, ignore |
| "No sound" bottom-right | 4+ seconds of silence | Check player / volume / Bluetooth headset |

## Subtitles don't match the video? Run the diagnostic

Double-click **`doctor.bat`** with the video playing. It does three things:

1. Listens to all sound cards at once and draws each one's level bar — you directly see which card the audio comes out of
2. Records 6 seconds from the loudest one and runs transcription, printing confidence per segment
3. Gives a verdict: no sound captured / wrong card / speech rejected as noise

**This bug is fixed.** Two root causes, neither is bad recognition:

- **Wrong sound card**: the old version only captured the "default speaker." A PC often has several outputs (motherboard, USB speakers, monitor HDMI, headset), and video audio doesn't always come out of the default device — capturing another card is like listening to an empty room. The program now opens **all loopback devices at once and auto-follows whichever is actually playing**, even switching devices mid-stream.
- **Hallucinated sentences over silence/music**: Whisper doesn't honestly output empty on silence — it invents a plausible English line ("Thank you.", "you", even whole fabricated passages), which then translates into subtitles unrelated to the video. Now gated with `no_speech_prob` / `avg_logprob` / `compression_ratio` confidence plus a blacklist of common hallucinations. Measured: 15 s of pure music → 0 subtitles; real speech → word-for-word.

## Controls: two ways, nothing to memorize

**Method one: press `Alt + M` for the menu** (easiest)

The popup lists every feature, each with its shortcut:

```
✓ Show English original    Alt+E
  Hide subtitle bar        Alt+H
  ─────────────────
  Larger font
  Smaller font
  Move subtitles up
  Move subtitles down
  Reset position & size
  ─────────────────
  Quit                     Alt+Q
```

**Method two: shortcuts — one rule, hold `Alt` and press a letter**

| Shortcut | Action | Mnemonic |
|---|---|---|
| `Alt + M` | Open settings menu | **M** = Menu |
| `Alt + H` | Hide / show subtitle bar | **H** = Hide |
| `Alt + E` | Show / hide English original | **E** = English |
| `Alt + Q` | Quit | **Q** = Quit |

The bottom-right of the bar always reads `Alt+M menu · Alt+Q quit`. (The old `Ctrl+Alt+…` combos are gone — no three-key presses.)

## Resource usage (measured)

| Item | Value |
|---|---|
| Disk | ~1.9 GB (runtime 1.1 GB + models 0.8 GB) |
| Runtime memory | ~2 GB (ASR 1 GB + translation 0.6 GB + buffers) |
| Startup | 8–15 s |
| Subtitle latency | English ~1.2–1.8 s (0.42 s pause detection + transcription); Chinese via Baidu online translation usually +0.1–0.3 s |
| Transcription speed | 11.7 s audio in 1.5 s (20-core CPU, ~7.7× realtime; 12 threads is the sweet spot) |

## Configuration

Create `config.json` in the program directory (override only what you need):

```json
{
  "model_size": "small",
  "cpu_threads": 12,
  "zh_size": 32,
  "show_en": true,
  "text_width": 66,
  "bottom_margin": 56
}
```

- `zh_size`: Chinese font size, 16–60
- `text_width`: subtitle bar width as % of screen
- `bottom_margin`: distance from screen bottom
- `cpu_threads`: transcription threads; 12 is the sweet spot on a 20-core machine (8/12/16/20 → 7.4/7.7/7.5/7.0× realtime), don't go higher

Online translation (Baidu): add a `baidu` block to `config.json` with your appid and secret. Quality/speed aligns with the mobile app; auto-falls back to local Marian when absent, rate-limited, or failing:

```json
{
  "baidu": {
    "appid": "your appid",
    "secret": "your secret",
    "plan": "advanced"
  }
}
```

`plan` is `standard` (1 QPS) or `advanced` (10 QPS, requires personal verification).

Bigger model: swap `models/faster-whisper-small` for the `medium` model directory and set `model_dir` in `config.json`. More accurate, ~1 s slower per sentence.

## FAQ

**No audio captured?**
Double-click `doctor.bat` (with the video playing) — it tells you which card the audio actually comes out of. The program opens all loopback devices and auto-follows the active one; plug/unplug headsets or switch Bluetooth speakers without restarting.

**Subtitles are English but unrelated to the picture?**
You're capturing a different audio stream (another player, a background browser tab), not misrecognizing. Watch the volume bar: it should jump while the video speaks. If it doesn't, you're not capturing — run `doctor.bat`.

**Does it break with headphones?**
No. It's WASAPI loopback capture, not a microphone — headphones still produce subtitles, with no ambient-noise interference.

**English only, no Chinese?**
The translation model failed to load — check the console. Run `.\.venv\Scripts\python.exe selftest.py` to print every stage's status.

**Need to re-download models?**
`.\.venv\Scripts\python.exe fetch_models.py` — pulls from the ModelScope China mirror with 6-thread segmented resume.

## File map

| File | Role |
|---|---|
| `main.py` | Main flow, config, CLI (`--devices` / `--wav` / `--console`) |
| `capture.py` | System-audio loopback capture (all devices at once, auto-follow the active one) |
| `vad.py` | Voice activity detection (energy method, adaptive noise floor) |
| `asr.py` | faster-whisper transcription + hallucination filtering |
| `mt.py` | opus-mt English→Chinese (beam=2; English on screen first, Chinese follows) |
| `overlay.py` | Win32 topmost transparent subtitle window + volume bar + tray icon + global hotkeys |
| `doctor.py` | Diagnostic: find card, capture 6 s, transcribe, give verdict |
| `doctor.bat` | Double-click to run diagnostic |
| `selftest.py` | Self-test: load models + translation sample + optional wav transcription |
| `play_test.py` | Play a test clip (same endpoint as capture, for verification) |
| `fetch_models.py` | Download models from the ModelScope mirror |
| `assets/icon.ico` | Tray icon |
| `demo.png` | Actual running screenshot |
| `menu.png` | `Alt+M` menu screenshot |

## Notes

This machine's Python lacks tkinter, so the subtitle window uses native Win32 (pywin32 + GDI) — no extra GUI framework, no impact on other programs.

Windows collapses new tray icons into the "…" overflow area by default; not finding it doesn't matter — `Alt + M` opens the same menu from anywhere.
