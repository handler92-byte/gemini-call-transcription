# Troubleshooting (seen in practice)

| Symptom | Cause | Fix |
|---------|-------|-----|
| `Server disconnected without sending a response` after minutes of silence | pro-preview model thinking too long on a 10-min segment | use the default `gemini-3.8-flash`, or `--segment-secs 300` with pro |
| Upload fails on a file whose name has Hebrew / spaces / brackets | Files API rejects some non-ASCII names | copy to an ASCII name (`call_001.wav`) and re-run |
| `TOO SHORT: 35 wpm` on every attempt | mostly hold music or a monologue in a language the profile does not describe | check the audio; if it is genuine speech, improve the `language` block or use `generic`; if it is non-speech, the flag is informational |
| `invalid JSON returned` repeatedly | model hit the output cap on a very dense segment | `--segment-secs 300` |
| Hebrew prints as `?` or raises `UnicodeEncodeError` | console encoding | the scripts reconfigure stdout to UTF-8; run with `python -I -u` and read `run.log` instead of the console |
| Nothing printed for minutes | block-buffered stdout | always run with `-u` |
| `429 RESOURCE_EXHAUSTED` | free-tier or per-minute quota | the script waits 20/40/60 s and retries; for a big batch, run it later or in smaller folders |
| `ffprobe: command not found` | ffmpeg not installed | Linux sandbox: `apt-get install -y ffmpeg`; Windows: `winget install Gyan.FFmpeg`, then open a new shell |
| `pip install google-genai` fails with a TLS / certificate error | corporate TLS inspection on the network | `pip install truststore` then `python -m pip --use-feature=truststore install google-genai`, or install from offline wheels |
| Speakers swapped in a segment | voices too alike over the phone | give sharper cues in `--speakers` (role, gender, phone vs. room); fix the one segment's JSON by hand and re-run `--readable-only` |
| Word opens the Hebrew .docx left-to-right | `--rtl` not passed | re-run `md_to_docx.py <folder> --rtl` |

## Cost and time rule of thumb
One request per 10 minutes of audio plus one readable request per recording. With
`gemini-3.8-flash` a 30-minute call is 3 segments, about 5-6 minutes wall time, plus the
readable pass (under a minute).

## Where things are
```
<out>/
  segments/   mono FLAC pieces (safe to delete after the run)
  raw/        one JSON per segment = checkpoints (keep until you are happy)
  <name>__turns.json
  <name>__VERBATIM.md
  <name>__READABLE.md
  <name>__VERBATIM.docx / __READABLE.docx   (after md_to_docx.py)
  RUN_SUMMARY.txt
  run.log
```

## Cowork: run takes far longer than the estimate (December 2026)

Seen on a 32-minute Hebrew call: 35 minutes in Cowork. Three causes, all fixed in 0.1.2:

- The 10-minute command limit killed the script twice in the middle of a Gemini request
  (`timeout 585` around the command), throwing away about 7 minutes of finished-but-unsaved work,
  and once more during the readable pass. Fix: `--time-budget 540`, no `timeout`, re-run on exit code 3.
- `finish=SAFETY` on the first segment: Gemini's default filter cut the output off mid-JSON.
  Fix: the script now sends safety settings with the threshold BLOCK_NONE.
- A venv built inside the sandbox took 3 minutes. Fix: `pip install --user --break-system-packages`.

Gemini itself also answers more slowly from Cowork: 2-6 minutes per 10-minute segment.

## Fast engine (`--engine fast`, added in 0.1.3)

- **No speakers, no timestamps.** The google-genai SDK (2.16) silently drops
  `transcription_config.mode` on `client.interactions.create`. The script calls the REST endpoint
  (`v1beta/interactions`) directly for that reason. Do not "simplify" it back to the SDK.
- **`transcription failed` at once (status failed, no steps).** Seen at peak hours. The script waits and
  retries, and the retry went through every time in testing.
- **`503 UNAVAILABLE ... high demand` at "Checking model...".** gemini-3.8-flash is busy. The script now
  retries and then falls down the model chain instead of stopping.
- **Speaker names look swapped.** Names are assigned by a text-only pass from what each label says, per
  segment. Check the `speaker_note` in the verbatim file's segment notes, and re-run with clearer
  `--speakers` cues, e.g. "the caller, a woman, asks about her son's claim".
- **One speaker holds a very long turn.** The speaker separator merged two similar voices. This was seen on a
  2-minute English-Yiddish clip. Use the default engine for that recording.
