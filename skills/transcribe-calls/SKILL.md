---
name: transcribe-calls
description: >
  This skill should be used when the user asks to "transcribe this call", "transcribe these
  recordings", "turn this audio into a transcript", "verbatim transcript", "readable transcript",
  "תמלול שיחה", "תמלל את ההקלטה", or hands over WAV/MP3/M4A/OGG recordings of phone calls, meetings
  or conversations in Hebrew, English, Yiddish or a mix. It runs a Gemini-API pipeline (ffmpeg
  segmentation, per-segment quality checks, stitched verbatim Markdown, a cleaned readable version,
  optional RTL .docx). Not for live captioning, not for music, not for single-speaker dictation
  shorter than a minute (just ask the model directly for those).
metadata:
  version: "0.1.3"
---

# Transcribe calls with Gemini

Produce two transcripts per recording: `<name>__VERBATIM.md` (every filler, timestamps,
`[?]` on uncertain words, `[unclear]` on lost stretches) and `<name>__READABLE.md` (same
content, fillers removed, paragraphs per speaker, nothing added). Optionally `.docx` copies.

Everything runs through three scripts in `scripts/`. Do not re-implement the pipeline in
chat and do not transcribe audio by listening to it yourself: the scripts exist because
long audio needs segmenting, checking and retrying, and a one-shot transcription silently
summarises.

## Procedure

### 1. Collect what the run needs (one question at a time)

- **Audio**: a file or a folder. Accepted: wav, mp3, m4a, aac, ogg, opus, flac, amr, webm, mp4.
  Copy files whose names contain Hebrew or other non-ASCII characters to ASCII names first
  (the Gemini upload rejects some of them).
- **Who is speaking and in what language**: pick a profile from `profiles/`:
  - `hebrew-phone-call` - Hebrew office call, speakers Caller / Office.
  - `bilingual-yiddish` - English / Yiddish / Hebrew conversation with chassidic terms.
  - `generic` - anything else, language detected from the audio.
  Override names and voice cues with `--speakers "C=Noa:the caller, higher voice;O=Dana:the office, closer voice"`
  when the user names the parties. Better speaker cues give better diarisation.
- **API key**: the user supplies it themselves. Never ask them to paste it into chat.
  Preferred: a file `gemini_key.txt` in the working folder that the user creates (one line,
  the key). Alternative: `GEMINI_API_KEY` already in the environment. Pass the file with
  `--key-file`. Never print, echo or copy the key.
- **Output folder**: default `<audio folder>/transcripts/`, or the outputs folder in Cowork.

### 2. Preflight

```bash
python -I scripts/preflight.py --key-file <key file> --in <audio>
```

Fix what fails before transcribing:
- `ffmpeg` missing: `apt-get install -y ffmpeg` (Linux sandbox) or `winget install Gyan.FFmpeg` (Windows).
- `google-genai` / `python-docx` missing: `pip install --user --break-system-packages -q google-genai python-docx`
  (about 15 seconds in Cowork). Do not build a venv for this: in Cowork that took 3 minutes.
- API unreachable: report the error text to the user and stop; do not retry in a loop.

Tell the user the estimate before starting a run longer than a few segments. In Cowork each
10-minute segment takes 2-6 minutes (Gemini is slower from the sandbox than the preflight's
1.5-2 minute figure), so a 30-minute call takes 15-25 minutes in all.

### 3. Transcribe

**In Cowork** (a shell command is killed after 10 minutes): always pass `--time-budget 540`, and
never wrap the command in `timeout` or run it in the background.

```bash
python3 -I -u scripts/transcribe.py --in <audio> --out <out folder> --profile hebrew-phone-call --key-file <key file> --time-budget 540 2>&1 | tee -a <out folder>/run.log | tail -15
```

- Exit code 3 and a last line starting `PAUSED before ...` mean the script stopped on purpose
  before a Gemini request that would not have finished in time. Nothing is lost. Run the exact
  same command again, and repeat until the last line is `done`. Each re-run skips the finished
  segments, so it costs only a few seconds of overhead.
- Why: `timeout` or the 10-minute kill stops the script in the middle of a Gemini request and
  throws away 2-6 minutes of work each time. `--time-budget` never starts a request it can't finish.
- Between runs, give the user a one-line progress note (segments done of total).

**Elsewhere** (Claude Code, a terminal): run without `--time-budget`; for long runs start it
in the background and read `run.log`; `-u` keeps the output unbuffered.

**Fast engine (opt-in): `--engine fast`.** Uses Google's dedicated transcription model
`gemini-transcribe-1`, released December 2026:
- **Speed:** about 20 seconds per 10-minute segment, plus 30-50 seconds to name the speakers. A 32-minute
  Hebrew call took about 6 minutes in all, including the readable pass.
- **Accuracy:** on that call it was as accurate on content as the default engine.
- **Limits (tell the user before using it):**
  - Not strictly verbatim: most fillers (אה, אממ) are dropped.
  - It has been seen to drop a "לא" / "not", which flipped one sentence.
  - Speakers come back as spk:0 / spk:1. The script names them from what each one says, not from the voice.
  - No Yiddish. The bilingual-yiddish profile refuses `--engine fast`.
  - On a 2-minute English-Yiddish clip it merged two voices into one speaker.
- **Use it** when the user asks for speed, or for a long Hebrew or English call where the default engine
  keeps pausing in Cowork.
- **Do not use it** when exact wording matters (a claim, a complaint, a quote): use the default engine.
- **Add terms** with `--vocab "name1;name2;term"`. Profile `vocabulary` and speaker names are added
  automatically.
- **Pieces:** segments are capped at 837 seconds, because speaker labels only work on pieces of
  15 minutes or less.

Common to both:
- The script turns Gemini's safety filter off. Calls about illness, disability, money or
  conflict otherwise come back cut off with `finish=SAFETY`. If a segment still reports
  `stopped by Gemini's safety filter`, the retry usually gets through.
- Resumable: finished segments are kept in `<out>/raw/*.json` and skipped on a re-run.
  To redo a segment, delete its JSON. To redo only the readable pass: `--readable-only`.
- Model: the script tries `gemini-3.8-flash` first, then falls down the chain. Pass
  `--model` only if the user asks for a specific one. Pro-preview models stall on 10-minute
  segments; if forced to use one, add `--segment-secs 300`.

### 4. Read the run summary and the flags

`<out>/RUN_SUMMARY.txt` and the end of `run.log` list each file with its segment count and
any `FAILED` segments. Each `*__VERBATIM.md` ends with "Segment notes (machine)": per segment,
the speaker note and the verification dict. Flags to report to the user:

| Flag | Meaning | What to do |
|------|---------|-----------|
| `TOO SHORT` | words per minute under 60 after retries | the model summarised; re-run that segment with `--segment-secs 300` |
| `ENDS EARLY` / `GAP` | minutes of audio not represented | check the audio at that time; often real silence, sometimes a drop |
| `DURATION MISMATCH` | model's idea of length is off | usually harmless; mention it |
| `segment N MISSING` | all attempts failed | re-run; if it keeps failing, split the audio with ffmpeg and run the piece alone |

Report the counts honestly: how many `[unclear]` turns, how many `[?]` words. Do not
"clean up" uncertain words yourself.

### 5. Optional: Word documents

```bash
python -I scripts/md_to_docx.py <out folder> --rtl
```

Use `--rtl` for Hebrew/Yiddish/Arabic transcripts (sets paragraph bidi so Word opens them
right-to-left); omit it for English-dominant ones. Open or render the result before handing
it over if a viewer is available.

### 6. Deliver

Hand back the READABLE file first, the VERBATIM file second, plus one paragraph: model used,
segments, flags, and the `[unclear]` / `[?]` counts. Never present the readable version as
exact wording; anything that matters is checked against the verbatim file or the audio.

## Rules

- The key stays in the user's file or environment. Never log it, never put it in a command
  the user will see, never write it into a transcript folder.
- Transcripts contain personal data. Keep them in the folder the user chose; do not upload
  them anywhere else and do not quote long passages back into chat unless asked.
- Never translate inside a transcript. Never resolve an `[unclear]` into words.
- One recording per run is fine; a folder of many is fine too. Do not parallelise several
  `transcribe.py` processes against the same output folder.

See `references/how-it-works.md` for the pipeline internals and `references/troubleshooting.md`
for errors seen in practice.
