#!/usr/bin/env python3
"""
transcribe.py -- verbatim transcription of recorded calls / conversations via the Gemini API.

Audio is cut into ~10-minute mono FLAC segments with ffmpeg, each segment is sent to Gemini
as one request (streamed, JSON out), the returned turns are checked in Python (words-per-minute
floor, gaps, early end, padded timeline), retried if the check fails, stitched into one
absolute-time transcript (VERBATIM.md + turns.json), and a second text-only pass writes a
cleaned READABLE.md.

    python -I -u transcribe.py --in <file-or-folder> --out <folder> --profile <profile.json>
    python -I -u transcribe.py --out <folder> --profile <profile.json> --readable-only

Speakers and language come from a profile JSON (see ../profiles/) or from --speakers/--language.
API key: GEMINI_API_KEY in the environment, or --key-file <path to a file holding the key>.
"""
import argparse, contextlib, json, os, re, subprocess, sys, time
from pathlib import Path

with contextlib.suppress(Exception):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

HERE = Path(__file__).resolve().parent
PROFILES = HERE.parent / "profiles"
AUDIO_EXT = {".wav", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".flac", ".amr", ".webm", ".mp4", ".wma", ".3gp"}

DEFAULT_SEG_SECS = 600   # segment length
OVERLAP = 3              # seconds of lead-in overlap between consecutive segments
# gemini-3.8-flash first: on 10-minute segments the pro-preview models think for minutes and the
# server drops the connection; flash answers in 60-100 s with good verbatim quality.
MODEL_CHAIN = ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-pro-latest", "gemini-3.1-pro-preview"]
FLOOR_WPM = 60           # below this the model almost certainly summarised

# ---------------------------------------------------------------- time budget
# Cowork kills a shell command after 10 minutes. A run killed in the middle of a Gemini request
# loses that request's work (2-6 minutes each). With --time-budget the script checks, before every
# Gemini request, whether the request is likely to finish inside the budget; if not, it stops
# cleanly with exit code 3 and the next run of the same command carries on from there.

T0 = time.time()
BUDGET = 0                                   # seconds; 0 = no limit
DEFAULT_EST = {"segment": 360, "readable": 300,    # first-request guesses, from Cowork runs Dec 2026
               "fast": 90, "map": 45}              # fast engine: ~20-25 s per 10-min segment on the PC
_timing = {"path": None, "data": {}}

class Paused(Exception):
    pass

def load_timing(out_dir: Path):
    p = out_dir / "timing.json"
    _timing["path"] = p
    with contextlib.suppress(Exception):
        _timing["data"] = json.loads(p.read_text(encoding="utf-8"))

def record_timing(kind, secs):
    _timing["data"].setdefault(kind, []).append(int(secs))
    if _timing["path"]:
        with contextlib.suppress(Exception):
            _timing["path"].write_text(json.dumps(_timing["data"]), encoding="utf-8")

def estimate(kind):
    vals = _timing["data"].get(kind, [])[-3:]
    return int(max(vals) * 1.15) if vals else DEFAULT_EST[kind]

def check_budget(kind, what):
    if not BUDGET:
        return
    used = time.time() - T0
    need = estimate(kind)
    # every run makes at least one request, so a too-high estimate can never stall the job
    if _timing.get("started") and used + need > BUDGET:
        raise Paused(f"{what}: about {need}s needed, {int(BUDGET - used)}s left of the {BUDGET}s budget")
    _timing["started"] = True

def safety_settings():
    """Phone calls about illness, disability, money or conflict trip Gemini's default filters
    (finish=SAFETY, empty or cut-off output). Transcription must not be filtered."""
    from google.genai import types
    cats = ["HARM_CATEGORY_HARASSMENT", "HARM_CATEGORY_HATE_SPEECH",
            "HARM_CATEGORY_SEXUALLY_EXPLICIT", "HARM_CATEGORY_DANGEROUS_CONTENT"]
    return [types.SafetySetting(category=c, threshold="BLOCK_NONE") for c in cats]

# ---------------------------------------------------------------- profile

def load_profile(args):
    prof = {}
    if args.profile:
        p = Path(args.profile)
        if not p.exists() and (PROFILES / f"{args.profile}.json").exists():
            p = PROFILES / f"{args.profile}.json"
        if not p.exists():
            sys.exit(f"profile not found: {args.profile} (looked in {PROFILES})")
        prof = json.loads(p.read_text(encoding="utf-8"))
    if args.speakers:
        prof["speakers"] = []
        for item in args.speakers.split(";"):
            item = item.strip()
            if not item: continue
            code, _, rest = item.partition("=")
            name, _, cue = rest.partition(":")
            prof["speakers"].append({"code": code.strip(), "name": name.strip() or code.strip(), "cue": cue.strip()})
    if args.language:
        prof["language"] = args.language
    prof.setdefault("speakers", [{"code": "S1", "name": "Speaker 1", "cue": "the first voice heard"},
                                 {"code": "S2", "name": "Speaker 2", "cue": "the second voice heard"}])
    prof.setdefault("language", "Write each stretch in the language actually spoken, in that language's "
                                "own script. Never translate.")
    prof.setdefault("readable_notes", "")
    prof.setdefault("gloss_language", "English")
    prof.setdefault("domain", "a recorded conversation")
    return prof

def speakers_block(prof):
    sp = prof["speakers"]
    lines = [f"SPEAKERS", f"Exactly {len(sp)} people:" if len(sp) > 1 else "One main speaker:"]
    for s in sp:
        cue = f" -- {s['cue']}" if s.get("cue") else ""
        lines.append(f'  "{s["code"]}" = {s["name"]}{cue}.')
    lines += ["Assign every turn by VOICE (age, pitch, timbre, channel quality), never by alternation.",
              "One speaker may hold the floor for many turns in a row while the other only says \"mm\", \"yeah\", \"כן\".",
              'If you truly cannot tell, use "?".']
    return "\n".join(lines)

VERBATIM = """VERBATIM MEANS VERBATIM
Keep every filler, repetition, false start, self-correction, half-sentence, "you know",
"nu", "אה", "אממ", "mm-hm", laughter [laughs], sighs. Do not tidy grammar. Do not merge
two turns into one smoother sentence. Do not replace a stumbling sentence with what the
speaker meant. Real speech is messy; a clean, well-formed transcript is a summary and a
summary is useless here.

WORK THROUGH THE AUDIO IN ORDER
Start at 00:00 of THIS segment and move forward to its end, minute by minute. Every minute
must be represented. Silence, ringing, hold music or non-speech of more than ~5 seconds is its
own turn with text "[silence]", "[ringing]", "[hold music]" or "[noise]" and real timestamps.
Do not stop early. Do not skip the "boring" parts.

ACCURACY -- NEVER INVENT
Phone audio is hard to make out. That is expected. The rule is: an honest gap beats a
plausible guess.
- A word you are not sure of -> write your best hearing followed by [?]
- A stretch you cannot make out at all -> "[unclear]" with its real start/end timestamps.
  Several seconds of unclear speech is fine to mark as one [unclear] turn.
- Names, numbers, dates, amounts, ID numbers: transcribe exactly as heard, digit by digit if
  spelled out; mark [?] when unsure. Never "correct" a number.
- Both talking at once -> transcribe both turns, "overlap": true on both.
- Timestamps must reflect real positions in this segment, MM:SS, segment-relative."""

def prompt_for(prof, seg_idx, n_segs, seg_len, overlap_note):
    codes = "|".join(s["code"] for s in prof["speakers"]) + "|?"
    return f"""Transcribe this audio verbatim. It is segment {seg_idx+1} of {n_segs} of a longer
recording of {prof['domain']}; this segment is about {seg_len} seconds long.
{overlap_note}

{speakers_block(prof)}

LANGUAGE AND SCRIPT
{prof['language']}

{VERBATIM}

Return JSON only -- no preamble, no markdown fences:
{{
  "segment_duration": "MM:SS",
  "speaker_note": "one sentence on how you told the voices apart in this segment",
  "turns": [
    {{"start":"MM:SS","end":"MM:SS","speaker":"{codes}","text":"...","overlap":false}}
  ]
}}"""

def readable_prompt(prof):
    names = ", ".join(f'"{s["code"]}" = {s["name"]}' for s in prof["speakers"])
    labels = ", ".join(f'"{s["name"]}:"' for s in prof["speakers"])
    return f"""Below is a VERBATIM transcript (JSON turns) of {prof['domain']}. Speakers: {names}.
Parts were hard to hear: words marked [?] are uncertain, "[unclear]" marks stretches nobody could make out.

Produce a CLEAR, READABLE transcript of the same conversation for a reader who was not there.

Rules:
- Keep the speakers' own words and order. Remove fillers (um, uh, you know, like, אה, אממ), stutters,
  false starts and exact repetitions. Lightly repair broken grammar so a sentence reads, but
  do NOT paraphrase, summarise, compress, or add anything that is not in the verbatim text.
  Every idea in the verbatim must appear; nothing new may appear.
- Merge consecutive turns of the same speaker into paragraphs. Keep a timestamp [MM:SS] at
  the start of each speaker block (the start time of its first turn).
- Keep each stretch in the language and script it was spoken in. The FIRST time a phrase from a
  language other than the main one appears, you may add a short {prof['gloss_language']} gloss in
  parentheses after it.
- Keep every [?] on the word it belongs to, and keep every [unclear] in place, so the reader
  knows what is uncertain. Never resolve an [unclear] into words. Never change a number.
- Speaker labels: {labels}. Unknown -> "Unknown:".
{prof['readable_notes']}
- Output plain Markdown text, no JSON, no code fences, no preamble, no commentary at the end.

VERBATIM TRANSCRIPT:
"""

# ---------------------------------------------------------------- helpers

def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"command failed: {' '.join(cmd)}\n{r.stderr[-2000:]}")
    return r.stdout

def duration(path):
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
               "-of", "default=nw=1:nk=1", str(path)])
    return float(out.strip())

def segment(src: Path, workdir: Path, seg_secs: int):
    """Mono 16 kHz FLAC segments of seg_secs with OVERLAP seconds of lead-in."""
    total = duration(src)
    segs = []
    start, idx = 0.0, 0
    while start < total - 1:
        lead = OVERLAP if idx > 0 else 0
        ss = start - lead
        length = min(seg_secs + lead, total - ss)
        dest = workdir / f"{src.stem}__seg{idx:02d}.flac"
        if not dest.exists():
            run(["ffmpeg", "-v", "error", "-y", "-ss", f"{ss:.3f}", "-t", f"{length:.3f}",
                 "-i", str(src), "-ac", "1", "-ar", "16000", "-c:a", "flac", str(dest)])
        segs.append({"path": dest, "offset": ss, "lead": lead, "length": length, "idx": idx})
        start += seg_secs
        idx += 1
    return segs, total

def mmss(s):
    s = max(0, int(round(s)))
    return f"{s//60:02d}:{s%60:02d}"

def to_secs(t):
    t = str(t).strip()
    parts = t.split(":")
    try:
        if len(parts) == 3:
            return int(parts[0])*3600 + int(parts[1])*60 + float(parts[2])
        if len(parts) == 2:
            return int(parts[0])*60 + float(parts[1])
        return float(t)
    except ValueError:
        return None

def strip_fences(txt):
    txt = (txt or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```[a-zA-Z]*\n", "", txt)
        txt = re.sub(r"\n```$", "", txt)
    return txt.strip()

def verify(doc, seg_len):
    turns = doc.get("turns", [])
    flags = []
    words = sum(len(str(t.get("text", "")).split()) for t in turns
                if not str(t.get("text", "")).startswith("["))
    minutes = seg_len / 60
    wpm = round(words / minutes) if minutes else 0
    nonspeech = sum((to_secs(t.get("end", 0)) or 0) - (to_secs(t.get("start", 0)) or 0)
                    for t in turns if str(t.get("text", "")).startswith("["))
    speech_min = max((seg_len - nonspeech) / 60, 0.5)
    if wpm < FLOOR_WPM and round(words / speech_min) < FLOOR_WPM:
        flags.append(f"TOO SHORT: {wpm} wpm")
    claimed = to_secs(doc.get("segment_duration", "0"))
    if claimed is not None and abs(claimed - seg_len) > 90:
        flags.append(f"DURATION MISMATCH: model says {int(claimed)}s, real {int(seg_len)}s")
    last_end = 0
    prev_end = 0
    for t in turns:
        s, e = to_secs(t.get("start", "")), to_secs(t.get("end", ""))
        if s is None or e is None:
            flags.append("BAD TIMESTAMP"); break
        if s - prev_end > 45:
            flags.append(f"GAP {mmss(prev_end)}-{mmss(s)}")
        prev_end = max(prev_end, e)
        last_end = max(last_end, e)
    if seg_len - last_end > 60:
        flags.append(f"ENDS EARLY at {mmss(last_end)} of {mmss(seg_len)}")
    if last_end > seg_len + 90:
        flags.append(f"PADDED: timeline runs to {mmss(last_end)}")
    unclear = sum(1 for t in turns if "[unclear]" in str(t.get("text", "")))
    uncertain = sum(str(t.get("text", "")).count("[?]") for t in turns)
    return {"words": words, "wpm": wpm, "turns": len(turns), "unclear_turns": unclear,
            "uncertain_words": uncertain, "flags": flags}

def resolve_model(client, preferred=None):
    for m in ([preferred] if preferred else MODEL_CHAIN):
        for attempt in range(3):
            try:
                client.models.generate_content(model=m, contents="hi")
                return m
            except Exception as e:
                msg = str(e)
                if "404" in msg or "NOT_FOUND" in msg:
                    print(f"    {m}: not available, trying next", flush=True); break
                if any(c in msg for c in TRANSIENT) and attempt < 2:
                    print(f"    {m}: busy ({msg[:60]}), retrying in {15*(attempt+1)}s", flush=True)
                    time.sleep(15 * (attempt + 1)); continue
                if any(c in msg for c in TRANSIENT):
                    print(f"    {m}: still busy, trying next", flush=True); break
                raise
    sys.exit("no candidate model responded")

TRANSIENT = ("503", "429", "500", "UNAVAILABLE", "RESOURCE_EXHAUSTED", "deadline", "timeout",
             "disconnected", "RemoteProtocolError", "ConnectError", "ReadError", "ReadTimeout")

def transcribe_segment(client, model, prof, seg, n_segs, out_dir: Path, retries=3):
    from google.genai import types
    dest = out_dir / f"{seg['path'].stem}.json"
    if dest.exists():
        return dest, "skipped (already done)"
    overlap_note = (f"Its first {seg['lead']} seconds overlap the end of the previous segment; "
                    f"transcribe them anyway." if seg["lead"] else "")
    prompt = prompt_for(prof, seg["idx"], n_segs, int(seg["length"]), overlap_note)
    last = None
    for attempt in range(retries + 1):
        up = None
        check_budget("segment", f"seg{seg['idx']:02d} attempt {attempt+1}")
        t_att = time.time()
        try:
            print(f"      attempt {attempt+1}: uploading", flush=True)
            up = client.files.upload(file=str(seg["path"]))
            while getattr(up.state, "name", str(up.state)) == "PROCESSING":
                time.sleep(2); up = client.files.get(name=up.name)
        except Exception as e:
            last = f"upload failed: {str(e)[:160]}"; print(f"      {last}", flush=True)
            time.sleep(10 * (attempt + 1)); continue
        raw_text = ""
        try:
            # stream so the connection carries bytes while the model works
            chunks, finish = [], None
            for ch in client.models.generate_content_stream(
                    model=model, contents=[up, prompt],
                    config=types.GenerateContentConfig(
                        temperature=0.2, response_mime_type="application/json",
                        max_output_tokens=65536, safety_settings=safety_settings())):
                if ch.text:
                    chunks.append(ch.text)
                if ch.candidates and ch.candidates[0].finish_reason:
                    finish = ch.candidates[0].finish_reason
            raw_text = "".join(chunks)
            record_timing("segment", time.time() - t_att)
            print(f"      got {len(raw_text)} chars, finish={finish}", flush=True)
            if "SAFETY" in str(finish) or "PROHIBITED" in str(finish):
                last = f"stopped by Gemini's safety filter ({len(raw_text)} chars)"
                print(f"      {last}", flush=True); continue
            doc = json.loads(strip_fences(raw_text))
        except json.JSONDecodeError:
            last = f"invalid JSON returned ({len(raw_text)} chars)"; print(f"      {last}", flush=True); continue
        except Exception as e:
            msg = str(e)
            if any(c in msg for c in TRANSIENT):
                wait = 20 * (attempt + 1); last = f"transient: {msg[:160]}"
                print(f"      {last} -- waiting {wait}s", flush=True); time.sleep(wait); continue
            raise
        finally:
            if up is not None:
                with contextlib.suppress(Exception):
                    client.files.delete(name=up.name)
        rep = verify(doc, seg["length"])
        fatal = [f for f in rep["flags"] if f.startswith(("TOO SHORT", "PADDED", "ENDS EARLY", "BAD"))]
        if fatal and attempt < retries:
            last = fatal[0]; print(f"      retry: {fatal[0]}", flush=True); time.sleep(3); continue
        doc["_segment"] = {k: (str(v) if isinstance(v, Path) else v) for k, v in seg.items()}
        doc["_verification"] = rep
        doc["_model"] = model
        dest.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        st = "OK" if not rep["flags"] else "FLAGGED: " + " | ".join(rep["flags"])
        return dest, f"{rep['words']}w {rep['wpm']}wpm {rep['unclear_turns']} unclear {rep['uncertain_words']} [?] -- {st}"
    return None, f"FAILED -- {last}"

# ---------------------------------------------------------------- fast engine (gemini-transcribe-1)
# Google's dedicated transcription model (Dec 2026). About 20 s per 10-minute segment instead of
# 1-6 minutes, speaker labels spk:0/spk:1 (up to 15-minute pieces), a custom vocabulary, no prompt.
# Measured on a 32-minute Hebrew call (11.12.2026): content as accurate as gemini-3.8-flash, BUT it
# drops most fillers even in verbatim mode and dropped some "לא" (one meaning flip). Hence opt-in.

FAST_MODEL = "gemini-transcribe-1"
FAST_BASE = "https://generativelanguage.googleapis.com/v1beta"
FAST_MAX_SEG = 840        # diarization works on pieces of 15 minutes or less (incl. the lead-in)

def fast_request(key, uri, mime, lang_codes, vocab):
    """One transcription over raw REST. The google-genai SDK (2.16) silently drops
    transcription_config.mode, which switches off speakers and timestamps."""
    import httpx
    h = {"x-goog-api-key": key, "Content-Type": "application/json"}
    body = {"model": FAST_MODEL,
            "input": [{"type": "audio", "uri": uri, "mime_type": mime}],
            "generation_config": {"transcription_config": {
                "language_codes": lang_codes, "custom_vocabulary": vocab[:1000],
                "mode": {"type": "verbatim", "diarization_mode": "speaker",
                         "timestamp_granularities": ["word"]}}},
            "background": True}
    r = httpx.post(f"{FAST_BASE}/interactions", headers=h, json=body, timeout=120)
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
    d = r.json(); iid = d["id"].split("/")[-1]; t0 = time.time()
    while d.get("status") not in ("completed", "failed", "cancelled", "incomplete"):
        if time.time() - t0 > 900:
            raise RuntimeError("timeout: no result after 15 minutes")
        time.sleep(4)
        g = httpx.get(f"{FAST_BASE}/interactions/{iid}", headers=h, timeout=60)
        if g.status_code >= 400:
            raise RuntimeError(f"HTTP {g.status_code}: {g.text[:300]}")
        d = g.json()
    if d.get("status") != "completed":
        raise RuntimeError(f"transcription {d.get('status')}: {str(d)[:300]}")
    return d

def fast_words(d):
    out = []
    for s in d.get("steps", []):
        for c in s.get("content", []):
            if not isinstance(c, dict): continue
            for a in c.get("annotations", []):
                if a.get("type") != "word_info": continue
                st = to_secs(str(a.get("start_offset", "0")).rstrip("s"))
                en = to_secs(str(a.get("end_offset", a.get("start_offset", "0"))).rstrip("s"))
                out.append((st or 0.0, en if en is not None else (st or 0.0),
                            a.get("speaker") or "?", str(a.get("text", "")).strip()))
    return out

def fast_turns(words, pause=8.0):
    """Words -> turns: a new turn at every speaker change or pause longer than `pause` seconds."""
    turns, cur = [], None
    for st, en, spk, w in words:
        if not w: continue
        if cur and spk == cur["speaker"] and st - cur["_end"] <= pause:
            cur["text"] += " " + w; cur["_end"] = en
        else:
            if cur: turns.append(cur)
            cur = {"_start": st, "_end": en, "speaker": spk, "text": w, "overlap": False}
    if cur: turns.append(cur)
    for t in turns:
        t["start"], t["end"] = mmss(t.pop("_start")), mmss(t.pop("_end"))
    return turns

def map_speakers(client, model, prof, turns):
    """Ask the text model which spk:N is which profile speaker, from what each one says."""
    from google.genai import types
    labels = sorted({t["speaker"] for t in turns})
    codes = [s["code"] for s in prof["speakers"]]
    if not labels:
        return {}, "no speech"
    if len(codes) == 1:
        return {l: codes[0] for l in labels}, "single profile speaker"
    sample = [{"s": t["speaker"], "x": t["text"][:300]} for t in turns[:80]]
    people = "\n".join(f'  "{s["code"]}" = {s["name"]}' + (f" -- {s['cue']}" if s.get("cue") else "")
                       for s in prof["speakers"])
    prompt = (f"These are speaker-labelled turns from {prof['domain']}. The labels {labels} come from an "
              f"automatic speaker separator. The people are:\n{people}\n\nDecide from what each label says "
              f"(who greets, who asks, who explains, names used) which person each label is. Return JSON only: "
              f'{{"map": {{"<label>": "<code or ?>"}}, "reason": "one sentence"}}\n\nTURNS:\n'
              + json.dumps(sample, ensure_ascii=False))
    for attempt in range(3):
        check_budget("map", "speaker naming")
        t0 = time.time()
        try:
            resp = client.models.generate_content(
                model=model, contents=prompt,
                config=types.GenerateContentConfig(temperature=0, response_mime_type="application/json",
                                                   safety_settings=safety_settings()))
            break
        except Exception as e:
            if attempt == 2 or not any(c in str(e) for c in TRANSIENT): raise
            time.sleep(15 * (attempt + 1))
    record_timing("map", time.time() - t0)
    doc = json.loads(strip_fences(resp.text))
    m = {k: v for k, v in (doc.get("map") or {}).items() if k in labels and v in codes + ["?"]}
    return m, doc.get("reason", "")

def transcribe_segment_fast(client, model, key, prof, seg, out_dir: Path, retries=3):
    dest = out_dir / f"{seg['path'].stem}.json"
    if dest.exists():
        return dest, "skipped (already done)"
    vocab = list(dict.fromkeys(prof.get("vocabulary", []) +
                               [s["name"] for s in prof["speakers"] if not s["name"].startswith("Speaker ")]))
    last = None
    for attempt in range(retries + 1):
        up = None
        check_budget("fast", f"seg{seg['idx']:02d} attempt {attempt+1}")
        t_att = time.time()
        try:
            up = client.files.upload(file=str(seg["path"]))
            while getattr(up.state, "name", str(up.state)) == "PROCESSING":
                time.sleep(2); up = client.files.get(name=up.name)
            d = fast_request(key, up.uri, getattr(up, "mime_type", None) or "audio/flac",
                             prof.get("language_codes", []), vocab)
            record_timing("fast", time.time() - t_att)
        except Exception as e:
            msg = str(e); last = msg[:200]
            # "failed" at once = busy (seen at peak hours, 11.12.2026); the retry usually goes through
            wait = 20 * (attempt + 1) if any(c in msg for c in TRANSIENT + ("HTTP 5", "failed")) else 5
            print(f"      attempt {attempt+1}: {last} -- waiting {wait}s", flush=True)
            time.sleep(wait); continue
        finally:
            if up is not None:
                with contextlib.suppress(Exception):
                    client.files.delete(name=up.name)
        words = fast_words(d)
        if not words:
            last = "no word annotations returned (speaker labels missing)"
            print(f"      attempt {attempt+1}: {last}", flush=True); continue
        turns = fast_turns(words)
        try:
            smap, reason = map_speakers(client, model, prof, turns)
        except Paused:
            raise
        except Exception as e:
            smap, reason = {}, f"speaker naming failed: {str(e)[:120]}"
        raw_labels = sorted({t["speaker"] for t in turns})
        for t in turns:
            t["speaker"] = smap.get(t["speaker"], "?")
        doc = {"segment_duration": mmss(seg["length"]), "turns": turns,
               "speaker_note": f"fast engine; labels {raw_labels} -> {smap}; {reason}"}
        rep = verify(doc, seg["length"])
        fatal = [f for f in rep["flags"] if f.startswith(("TOO SHORT", "ENDS EARLY", "BAD"))]
        if fatal and attempt < retries:
            last = fatal[0]; print(f"      retry: {fatal[0]}", flush=True); continue
        doc["_segment"] = {k: (str(v) if isinstance(v, Path) else v) for k, v in seg.items()}
        doc["_verification"] = rep
        doc["_model"] = FAST_MODEL
        doc["_usage"] = d.get("usage", {})
        dest.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        st = "OK" if not rep["flags"] else "FLAGGED: " + " | ".join(rep["flags"])
        return dest, f"{rep['words']}w {rep['wpm']}wpm, speakers {smap} -- {st}"
    return None, f"FAILED -- {last}"

def stitch(segs, out_dir: Path):
    """Combine segment JSONs into one absolute-time turn list; drop overlap lead-ins."""
    turns, notes = [], []
    for seg in segs:
        p = out_dir / f"{seg['path'].stem}.json"
        if not p.exists():
            notes.append(f"segment {seg['idx']} MISSING (failed)"); continue
        doc = json.loads(p.read_text(encoding="utf-8"))
        notes.append(f"seg{seg['idx']:02d}: {doc.get('speaker_note','')}  // {doc['_verification']}")
        for t in doc.get("turns", []):
            s, e = to_secs(t.get("start", "")), to_secs(t.get("end", ""))
            if s is None: continue
            if e is None: e = s
            if seg["lead"] and e <= seg["lead"] + 1:     # entirely inside the overlap lead-in
                continue
            turns.append({"start": seg["offset"] + s, "end": seg["offset"] + e,
                          "speaker": t.get("speaker", "?"), "text": str(t.get("text", "")).strip(),
                          "overlap": bool(t.get("overlap", False)), "seg": seg["idx"]})
    turns.sort(key=lambda t: (t["start"], t["seg"]))
    return turns, notes

def write_verbatim(prof, src_stem, turns, notes, total, out_dir: Path):
    names = {s["code"]: s["name"] for s in prof["speakers"]}; names["?"] = "Unknown"
    legend = ", ".join(f"{s['code']} = {s['name']}" + (f" ({s['cue']})" if s.get("cue") else "")
                       for s in prof["speakers"])
    md = [f"# Verbatim transcript -- {src_stem}", "",
          f"Recording length: {mmss(total)}. Speakers: {legend}. "
          f"`word[?]` = uncertain hearing; `[unclear]` = could not be made out. "
          f"Transcribed with Gemini in {len(notes)} segment(s); timestamps are approximate.", ""]
    if prof.get("_engine") == "fast":
        md += [f"> **Fast engine ({FAST_MODEL}).** Not strictly verbatim: most fillers are dropped, and this "
               f"model has been seen to drop a negation (\"לא\" / \"not\"). Speaker names were assigned from the "
               f"content, not the voice. Check any sentence that matters against the audio.", ""]
    for t in turns:
        lab = names.get(t["speaker"], t["speaker"])
        ov = " (overlapping)" if t["overlap"] else ""
        md.append(f"**[{mmss(t['start'])}-{mmss(t['end'])}] {lab}{ov}:** {t['text']}")
        md.append("")
    md += ["", "---", "", "## Segment notes (machine)", ""] + [f"- {n}" for n in notes]
    (out_dir / f"{src_stem}__VERBATIM.md").write_text("\n".join(md), encoding="utf-8")
    (out_dir / f"{src_stem}__turns.json").write_text(json.dumps(turns, ensure_ascii=False, indent=1), encoding="utf-8")

def readable(client, model, prof, src_stem, turns, out_dir: Path, total):
    from google.genai import types
    compact = [{"t": mmss(t["start"]), "s": t["speaker"], "x": t["text"]} for t in turns]
    body = readable_prompt(prof) + json.dumps(compact, ensure_ascii=False)
    text = ""
    for attempt in range(3):
        check_budget("readable", f"readable pass attempt {attempt+1}")
        t_att = time.time()
        try:
            resp = client.models.generate_content(
                model=model, contents=body,
                config=types.GenerateContentConfig(temperature=0.2, max_output_tokens=65536,
                                                   safety_settings=safety_settings()))
            record_timing("readable", time.time() - t_att)
            text = strip_fences(resp.text)
            if not text:
                raise RuntimeError("empty readable output")
            break
        except Exception as e:
            if attempt == 2: raise
            time.sleep(20 * (attempt + 1))
    head = (f"# Readable transcript -- {src_stem}\n\n"
            f"Recording length: {mmss(total)}. Cleaned from the verbatim transcript (fillers and false "
            f"starts removed, grammar lightly repaired, nothing added). `word[?]` = uncertain hearing; "
            f"`[unclear]` = could not be made out. Check anything that matters against the verbatim "
            f"file or the audio.\n\n")
    (out_dir / f"{src_stem}__READABLE.md").write_text(head + text, encoding="utf-8")
    vw = sum(len(t["text"].split()) for t in turns if not t["text"].startswith("["))
    rw = len(text.split())
    return vw, rw

def collect_audio(src):
    p = Path(src)
    if p.is_file():
        return [p]
    files = [f for f in sorted(p.iterdir()) if f.is_file() and f.suffix.lower() in AUDIO_EXT]
    return files

def read_key_file(path):
    """The key is the last non-empty line without spaces; label lines like 'Gemini API key' are skipped."""
    lines = [l.strip() for l in Path(path).read_text(encoding="utf-8-sig").splitlines()]
    cands = [l for l in lines if l and not any(c.isspace() for c in l)]
    if not cands:
        sys.exit(f"no key found in {path} (expected one line holding the key)")
    k = cands[-1]
    return k.split("=", 1)[1].strip().strip('"\'') if k.upper().startswith(("GEMINI_API_KEY=", "API_KEY=")) else k

def get_key(args):
    if args.key_file:
        return read_key_file(args.key_file)
    return os.environ.get("GEMINI_API_KEY") or sys.exit(
        "No API key: set GEMINI_API_KEY or pass --key-file <file containing the key>")

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--in", dest="src", help="audio file or folder of audio files")
    ap.add_argument("--out", dest="dst", required=True, help="output folder")
    ap.add_argument("--profile", help="profile JSON path, or a name from the profiles/ folder")
    ap.add_argument("--speakers", help='override: "A=Name:voice cue;B=Name:voice cue"')
    ap.add_argument("--language", help="override: language/script instructions text")
    ap.add_argument("--model", help="Gemini model id (default: first reachable of the chain)")
    ap.add_argument("--key-file", help="file containing the Gemini API key")
    ap.add_argument("--segment-secs", type=int, default=DEFAULT_SEG_SECS)
    ap.add_argument("--readable-only", action="store_true", help="re-run only the readable pass")
    ap.add_argument("--skip-readable", action="store_true")
    ap.add_argument("--time-budget", type=int, default=0,
                    help="stop cleanly (exit code 3) before a Gemini request that would not finish within "
                         "this many seconds of the start; re-run the same command to continue. "
                         "Use 540 in Cowork, where a command is killed after 10 minutes.")
    ap.add_argument("--engine", choices=["gemini", "fast"], default="gemini",
                    help="gemini (default): prompted verbatim transcription, speaker names from voice cues. "
                         f"fast: {FAST_MODEL}, about 5x faster, drops most fillers, see SKILL.md before using.")
    ap.add_argument("--vocab", help='fast engine: extra terms, "term1;term2;..." (names, places, jargon)')
    a = ap.parse_args()
    global BUDGET
    BUDGET = a.time_budget
    if not a.src and not a.readable_only:
        sys.exit("--in is required unless --readable-only")
    prof = load_profile(a)
    if a.engine == "fast":
        if prof.get("fast_supported") is False:
            sys.exit(f"The fast engine does not support this profile ({prof.get('name')}): "
                     f"{prof.get('fast_note', 'its language is not covered')}. Run without --engine fast.")
        if a.vocab:
            prof["vocabulary"] = prof.get("vocabulary", []) + [v.strip() for v in a.vocab.split(";") if v.strip()]
        if a.segment_secs + OVERLAP > FAST_MAX_SEG:
            a.segment_secs = FAST_MAX_SEG - OVERLAP
            print(f"    fast engine: segments capped at {a.segment_secs}s (speaker labels need <= 15 min)", flush=True)
        prof["_engine"] = "fast"
    from google import genai
    from google.genai import types
    key = get_key(a)
    client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=600_000))
    out = Path(a.dst); work = out / "segments"; raw = out / ("raw_fast" if a.engine == "fast" else "raw")
    for d in (out, work, raw): d.mkdir(parents=True, exist_ok=True)
    load_timing(out)
    print("Checking model...", flush=True); model = resolve_model(client, a.model); print(f"    using {model}\n", flush=True)
    a._key = key
    try:
        run_files(a, prof, client, model, out, work, raw)
    except Paused as p:
        print(f"\nPAUSED before {p} -- finished work is saved. "
              f"Run the same command again to continue.", flush=True)
        sys.exit(3)

def readable_up_to_date(out: Path, raw: Path, stem):
    r = out / f"{stem}__READABLE.md"
    segs = list(raw.glob(f"{stem}__seg*.json"))
    return r.exists() and segs and r.stat().st_mtime >= max(p.stat().st_mtime for p in segs)

def run_files(a, prof, client, model, out, work, raw):
    files = collect_audio(a.src) if a.src else []
    if a.readable_only and not files:
        files = sorted({p.name.split("__seg")[0] for p in raw.glob("*__seg*.json")})
    if not files: sys.exit("no audio files found")
    summary = []
    for f in files:
        stem = f.stem if isinstance(f, Path) else f
        print(f"== {stem}", flush=True)
        if isinstance(f, Path):
            segs, total = segment(f, work, a.segment_secs)
        else:   # readable-only from existing segment JSONs
            segs = []
            for p in sorted(raw.glob(f"{stem}__seg*.json")):
                d = json.loads(p.read_text(encoding="utf-8"))["_segment"]; d["path"] = Path(d["path"]); segs.append(d)
            total = max(s["offset"] + s["length"] for s in segs)
        print(f"   {mmss(total)} -> {len(segs)} segments", flush=True)
        failed = 0
        if not a.readable_only:
            for seg in segs:
                t0 = time.time()
                if a.engine == "fast":
                    dest, msg = transcribe_segment_fast(client, model, a._key, prof, seg, raw)
                else:
                    dest, msg = transcribe_segment(client, model, prof, seg, len(segs), raw)
                if dest is None: failed += 1
                print(f"   seg{seg['idx']:02d} [{mmss(seg['offset'])}+]: {msg}  ({int(time.time()-t0)}s)", flush=True)
        turns, notes = stitch(segs, raw)
        write_verbatim(prof, stem, turns, notes, total, out)
        print(f"   verbatim: {len(turns)} turns written", flush=True)
        line = f"{stem}: {mmss(total)}, {len(segs)} seg, {len(turns)} turns"
        if failed: line += f", {failed} segment(s) FAILED"
        if not a.skip_readable and turns and not a.readable_only and readable_up_to_date(out, raw, stem):
            print("   readable: already up to date, skipped", flush=True)
            line += ", readable (kept)"
        elif not a.skip_readable and turns:
            vw, rw = readable(client, model, prof, stem, turns, out, total)
            print(f"   readable: {rw} words from {vw} verbatim words ({round(100*rw/max(vw,1))}%)", flush=True)
            line += f", readable {rw}w/{vw}w"
        summary.append(line)
    (out / "RUN_SUMMARY.txt").write_text(
        (f"engine: fast ({FAST_MODEL}); speaker naming + readable pass: {model}\n" if a.engine == "fast"
         else f"model: {model}\n") +
        f"profile: {a.profile or 'inline'}\n" + "\n".join(summary) + "\n", encoding="utf-8")
    print("\n== summary"); print("\n".join(summary)); print("\ndone", flush=True)

if __name__ == "__main__":
    main()
