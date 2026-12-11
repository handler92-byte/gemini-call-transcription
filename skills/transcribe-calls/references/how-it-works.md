# How the pipeline works

## Segmentation
`ffprobe` reads the duration; `ffmpeg` writes mono 16 kHz FLAC segments of `--segment-secs`
(default 600 s) into `<out>/segments/`. From the second segment on, each one starts 3 s
early (overlap lead-in) so no word is cut; turns that end inside the lead-in are dropped
when stitching.

## One Gemini request per segment
The segment file is uploaded through the Files API, then `generate_content_stream` is
called with the audio and the prompt (temperature 0.2, JSON response, 65k output tokens).
Streaming matters: without it, long thinking phases produce no bytes and the connection is
dropped after ~4 minutes. The uploaded file is deleted from the API after each attempt.

The prompt is built from the profile:
- `speakers` -> codes, names and voice cues; the model is told to assign by voice, never by
  alternation, and to use `?` when unsure.
- `language` -> script rules (what goes in Hebrew letters, what stays Latin, numbers).
- fixed VERBATIM block -> keep fillers, cover every minute, mark `[?]` and `[unclear]`,
  overlap flag, segment-relative timestamps.

## Python-side verification per segment
`verify()` computes words per minute (non-speech turns excluded), checks the claimed
duration, looks for gaps over 45 s, an early end (over 60 s before the real end) or a padded
timeline (over 90 s past it). `TOO SHORT`, `ENDS EARLY`, `PADDED` and `BAD TIMESTAMP` trigger
a retry (3 retries); the others are recorded as flags. The verification dict is stored in the
segment JSON and printed in the VERBATIM file's "Segment notes".

## Stitching
Segment JSONs are merged into absolute-time turns (`<name>__turns.json`), sorted, and written
as `<name>__VERBATIM.md`: `**[MM:SS-MM:SS] Name:** text`, `(overlapping)` where both spoke.

## Readable pass
A text-only request: the compact turn list plus rules (remove fillers, merge same-speaker
turns, keep `[?]` and `[unclear]`, never add, never change a number, speaker labels from
the profile). Output is `<name>__READABLE.md` with a header that says it is derived.

## Resumability
Every segment JSON in `<out>/raw/` is a checkpoint. Re-running skips them. `--readable-only`
rebuilds VERBATIM and READABLE from the existing JSONs without touching the audio.

## Model chain
`gemini-3.8-flash` -> `gemini-3.6-flash` -> `gemini-pro-latest` -> `gemini-3.1-pro-preview`.
The first model that answers a one-word test request is used for the whole run. Measured
on 2.11.2026: flash answers a 10-minute segment in 60-100 s with fillers kept and Hebrew in
Hebrew letters; pro-preview stalled for over 4 minutes and the server dropped the connection.

## Profile JSON fields
| field | use |
|-------|-----|
| `domain` | one phrase describing the recording, inserted into the prompt |
| `speakers[]` | `code`, `name`, `cue` (voice description) |
| `language` | full language/script instruction block |
| `readable_notes` | extra bullet(s) appended to the readable-pass rules |
| `gloss_language` | language of the optional first-appearance gloss in the readable pass |
