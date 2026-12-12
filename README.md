# gemini-call-transcription

**Download:** [gemini-call-transcription-0.1.3.plugin](https://github.com/handler92-byte/gemini-call-transcription/raw/main/download/gemini-call-transcription-0.1.3.plugin)

A Cowork plugin with one skill, **transcribe-calls**: verbatim and readable transcripts of
recorded calls and conversations (Hebrew, English, Yiddish or mixed) through the Gemini API.

What it produces per recording:

| File | What it is |
|------|-----------|
| `<name>__VERBATIM.md` | every word, filler and false start, timestamps, `word[?]` for uncertain hearing, `[unclear]` for lost stretches |
| `<name>__READABLE.md` | the same conversation cleaned for reading: fillers out, paragraphs per speaker, nothing added |
| `<name>__turns.json` | machine-readable turns (start, end, speaker, text) |
| `*.docx` | optional Word copies, right-to-left for Hebrew |
| `RUN_SUMMARY.txt`, `run.log` | what ran, which model, which segments were flagged |

## Install in Cowork

1. In a browser signed in to claude.ai, open https://claude.ai/plugins.
2. Click **Add** → **Upload plugin**, choose the `.plugin` file you downloaded, check the preview,
   click **Upload**. The plugin page then shows "Added" and the version.
3. The Claude desktop app (Cowork) pulls the plugin down by itself within a few minutes.

To update: raise the version in `.claude-plugin/plugin.json`, rebuild the `.plugin`, upload it
the same way. (Verified 25.11.2026.)

## Before the first run (you do this once)

- **Gemini API key.** Create it yourself at https://aistudio.google.com/apikey. Put it in a
  text file called `gemini_key.txt` inside the folder you will give Cowork access to (for
  example the folder with the recordings). The key goes on its own line; a label line above
  it is fine. Never paste the key into the chat.
- **Recordings folder.** In Cowork, give the task access to the folder that holds the audio
  and the key file. WAV, MP3, M4A, OGG, OPUS, FLAC, AMR, WEBM and MP4 are accepted.
  Rename files with Hebrew letters in the name to plain ASCII first (the upload rejects some).

## Run it in Cowork

Open a Cowork task on the recordings folder and say, for example:

> Transcribe the recordings in this folder with the transcribe-calls skill. Profile
> hebrew-phone-call, the two speakers are the caller and Dana from the office. The key is in
> gemini_key.txt. Put the transcripts in a `transcripts` subfolder and make RTL Word files too.

Cowork then:
1. Runs the preflight (ffmpeg, Python packages, key, API reachability, audio duration) and
   tells you how many segments and roughly how long it will take.
2. Runs the transcription, one Gemini request per 10 minutes of audio, with automatic
   retries and a quality check on every segment.
3. Reports: model used, segments, flags, how many `[unclear]` turns and `[?]` words.
4. Optionally converts to `.docx` (`--rtl` for Hebrew).

Useful follow-ups in the same task:
- "Redo only the readable version" → `--readable-only`, no audio is re-sent.
- "Segment 3 has the speakers swapped" → fix that JSON in `raw/`, then `--readable-only`.
- "Use shorter segments" → `--segment-secs 300` (needed if a pro model is forced).

## Profiles

| Profile | Use for |
|---------|---------|
| `hebrew-phone-call` | Hebrew office calls; speakers Caller / Office |
| `bilingual-yiddish` | English / Yiddish / Hebrew conversations with chassidic terms |
| `generic` | anything else; language detected from the audio |

Speaker names and voice cues can be overridden on any profile:
`--speakers "C=Noa:the caller, higher voice;O=Dana:office, closer voice"`.
To add a profile, copy one of the JSON files in `skills/transcribe-calls/profiles/` and edit it.

## Running the same thing outside Cowork (Claude Code or a terminal)

```
python -I scripts/preflight.py --key-file gemini_key.txt --in <audio folder>
python -I -u scripts/transcribe.py --in <audio folder> --out <audio folder>/transcripts --profile hebrew-phone-call --key-file gemini_key.txt
python -I scripts/md_to_docx.py <audio folder>/transcripts --rtl
```

Requirements: Python 3.10+, `pip install google-genai python-docx`, ffmpeg on PATH.
Set `GEMINI_API_KEY` in the environment instead of `--key-file` if you prefer.

## Notes

- Default model `gemini-3.8-flash`: measured on 2.11.2026 as 60-100 s per 10-minute segment with
  fillers kept and Hebrew in Hebrew letters. Pro-preview models stall on 10-minute segments.
- Transcripts contain personal data. They stay in the folder you chose; the uploaded audio
  segments are deleted from the Gemini Files API after each request.
- A Gemini API key on Google's paid tier is billed per audio second; on the free tier the
  script backs off on quota errors and continues.

## Author

Made by Menachem Handler. More of what I build with Claude, including my organization drawn
as a subway map, is on my Claude Explore profile:
[claude.ai/u/menachemhandler](https://claude.ai/u/menachemhandler).

## Licence

MIT. See [LICENSE](LICENSE). Not affiliated with Google or Anthropic.
