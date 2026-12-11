#!/usr/bin/env python3
"""preflight.py -- check that this environment can run the transcription.

    python -I preflight.py [--key-file <path>] [--in <audio file or folder>]

Checks: ffmpeg + ffprobe on PATH, python packages (google-genai, python-docx), an API key,
that the key reaches the Gemini API, which model of the chain answers, and (optionally) that
the input audio is readable and how long it is. Prints PASS/FAIL per item and exits 1 on any FAIL.
Never prints the key.
"""
import argparse, contextlib, os, shutil, subprocess, sys
from pathlib import Path

with contextlib.suppress(Exception):
    sys.stdout.reconfigure(encoding="utf-8")

MODEL_CHAIN = ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-pro-latest", "gemini-3.1-pro-preview"]
AUDIO_EXT = {".wav", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".flac", ".amr", ".webm", ".mp4", ".wma", ".3gp"}
fails = 0

def report(ok, label, detail=""):
    global fails
    if not ok: fails += 1
    print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f" -- {detail}" if detail else ""), flush=True)

ap = argparse.ArgumentParser()
ap.add_argument("--key-file"); ap.add_argument("--in", dest="src")
a = ap.parse_args()

for tool in ("ffmpeg", "ffprobe"):
    p = shutil.which(tool)
    report(bool(p), tool, p or "not on PATH (install ffmpeg: apt-get install -y ffmpeg / winget install Gyan.FFmpeg)")

for mod, pipname in (("google.genai", "google-genai"), ("docx", "python-docx")):
    try:
        __import__(mod); report(True, pipname)
    except Exception as e:
        report(False, pipname, f"pip install {pipname}  ({type(e).__name__})")

key = None
if a.key_file:
    kp = Path(a.key_file)
    if kp.exists():
        lines = [l.strip() for l in kp.read_text(encoding="utf-8-sig").splitlines()]
        cands = [l for l in lines if l and not any(c.isspace() for c in l)]
        key = cands[-1] if cands else None
        if key and key.upper().startswith(("GEMINI_API_KEY=", "API_KEY=")):
            key = key.split("=", 1)[1].strip().strip('"\'')
        report(bool(key), "key file", f"{kp} ({'key line found' if key else 'NO KEY LINE'})")
    else:
        report(False, "key file", f"{kp} does not exist")
else:
    key = os.environ.get("GEMINI_API_KEY")
    report(bool(key), "GEMINI_API_KEY in environment", "" if key else "not set (or pass --key-file)")

if key:
    try:
        from google import genai
        client = genai.Client(api_key=key)
        chosen = None
        for m in MODEL_CHAIN:
            try:
                client.models.generate_content(model=m, contents="hi"); chosen = m; break
            except Exception as e:
                if "404" in str(e) or "NOT_FOUND" in str(e): continue
                raise
        report(bool(chosen), "Gemini API reachable", f"model {chosen}" if chosen else "no model of the chain answered")
    except Exception as e:
        report(False, "Gemini API reachable", f"{type(e).__name__}: {str(e)[:200]}")

if a.src:
    p = Path(a.src)
    files = [p] if p.is_file() else ([f for f in sorted(p.iterdir()) if f.suffix.lower() in AUDIO_EXT] if p.is_dir() else [])
    report(bool(files), "input audio", f"{len(files)} file(s)" if files else f"nothing readable at {p}")
    total = 0.0
    for f in files[:50]:
        try:
            out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                  "-of", "default=nw=1:nk=1", str(f)], capture_output=True, text=True)
            d = float(out.stdout.strip()); total += d
            print(f"       {f.name}: {int(d//60):02d}:{int(d%60):02d}")
        except Exception as e:
            report(False, f"probe {f.name}", str(e)[:120])
    if files:
        print(f"       total {int(total//60)} min -> roughly {int(total//600)+len(files)} Gemini requests, "
              f"~1.5-2 min each with gemini-3.8-flash")

print("\nALL CHECKS PASSED" if not fails else f"\n{fails} CHECK(S) FAILED", flush=True)
sys.exit(1 if fails else 0)
