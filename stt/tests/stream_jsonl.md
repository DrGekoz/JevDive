# jevdive-stt: WAV-through harness for the `--stream-jsonl` protocol

What this proves, without a physical microphone:

- `jevdive-stt --stream-jsonl --model <id>` prints one JSON object per stdout
  line, flushed: `partial` lines while speech is being decoded and one `final`
  at the pause. `t` is seconds (float, 2 dp) since the process started.
- stdin carries line commands: `stop` ends the process cleanly; `select-model <id>`
  swaps models in place. Closing stdin also stops it (the parent went away).
- A model without streaming support never emits partials: the recorded utterance
  goes through the batch path and still ends in one `final`.
- `--transcribe-file <wav> --model <id> --jsonl` (the batch path JevDive's
  `stt_sidecar.transcribe_file` calls) prints one `final` line and exits.

`--audio-file <wav>` replays a WAV through the same VAD (`EarshotVad` +
`SmoothedVad` in `audio_toolkit`'s `CaptureSink`) and utterance endpointing as
the microphone, paced at real time, while stdin still carries commands. It is a
test harness only; JevDive never passes it.

## 1. Sample WAV to generate (16 kHz mono, 16-bit PCM)

Real speech, not a tone: the model has to hear words. Windows SAPI
(`System.Speech`) speaks the sentence, ffmpeg resamples it to the exact format
the sidecar accepts (16-bit PCM integer, 16 kHz, mono — anything else is
rejected with exit code 2).

From git-bash (run in `F:/aaaaaVIBECODING/JevDive/stt`):

```bash
mkdir -p tests/fixtures
powershell -NoProfile -Command "Add-Type -AssemblyName System.Speech; \$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; \$s.Rate = -1; \$s.SetOutputToWaveFile('$(cygpath -w "$PWD/tests/fixtures/raw_tts.wav")'); \$s.Speak('Jev, what time is it in Melbourne?'); \$s.Dispose()"
ffmpeg -y -loglevel error -i tests/fixtures/raw_tts.wav -ar 16000 -ac 1 -c:a pcm_s16le tests/fixtures/hello_16k.wav
rm tests/fixtures/raw_tts.wav
```

Check the format (must say `pcm_s16le`, 16000, 1, 16):

```bash
ffprobe -v error -show_entries stream=codec_name,sample_rate,channels,bits_per_sample -of default=nw=1 tests/fixtures/hello_16k.wav
```

The reference file generated on the dev box was 108,532 bytes (~3.4 s of speech:
"Jev, what time is it in Melbourne?").

A 1.5 s silent WAV, to prove nothing is emitted (no speech → no partial, no
final):

```bash
ffmpeg -y -loglevel error -f lavfi -i anullsrc=r=16000:cl=mono -t 1.5 -c:a pcm_s16le tests/fixtures/silence_16k.wav
```

A model file must be installed first: JevDive downloads into
`%LOCALAPPDATA%\JevDive\models\stt\` (catalog filename, e.g.
`parakeet-unified-en-0.6b-Q8_0.gguf`). Put one there (Voice & STT tab, or copy
a GGUF by hand), or point `--models-dir <dir>` at a folder holding one.

```bash
# what the sidecar can see (ids --model accepts)
./bin/jevdive-stt.exe --list-models
```

## 2. Streaming model through the WAV harness

`parakeet-unified-en-0.6b` and `nemotron-3.5-asr-streaming-0.6b` are streaming
models in Handy's catalog (`capabilities.streaming: true`); the loaded model's
own capabilities decide at runtime.

git-bash:

```bash
( sleep 7; printf 'stop\n' ) | ./bin/jevdive-stt.exe --stream-jsonl --model parakeet-unified-en-0.6b --audio-file tests/fixtures/hello_16k.wav
echo "exit=$?"
```

PowerShell (same pipe, through cmd's `ping` as the delay):

```powershell
cmd /c "( ping -n 7 127.0.0.1 >nul & echo stop ) | .\bin\jevdive-stt.exe --stream-jsonl --model parakeet-unified-en-0.6b --audio-file tests\fixtures\hello_16k.wav"
```

Expected stdout (values illustrative — the text is the model's, `t` is
wall-clock from process start, rounded to 2 dp):

```json
{"type":"partial","text":"Jev","model":"parakeet-unified-en-0.6b","t":1.23}
{"type":"partial","text":"Jev, what time","model":"parakeet-unified-en-0.6b","t":1.61}
{"type":"partial","text":"Jev, what time is it","model":"parakeet-unified-en-0.6b","t":2.05}
{"type":"partial","text":"Jev, what time is it in Melbourne","model":"parakeet-unified-en-0.6b","t":2.60}
{"type":"final","text":"Jev, what time is it in Melbourne?","model":"parakeet-unified-en-0.6b","t":4.12}
```

Rules the output obeys:

- every line is one JSON object with exactly `type` (`partial`|`final`),
  `text`, `model`, `t`; every line is flushed as it is written;
- partials never repeat (a `partial` is printed only when the text changed),
  and `t` strictly increases;
- the `final` arrives once, shortly after the speech pause (VAD offline
  hangover 450 ms + 350 ms idle gap), and its `text` is the normalized final
  transcript (`committed + tentative` is only used for partials);
- stdout is only JSON lines. Logs (`[jevdive-stt INFO] ...`) go to stderr, so
  `2>err.log` keeps stdout clean.

A silent WAV (`--audio-file tests/fixtures/silence_16k.wav`) prints **nothing**
on stdout and waits for `stop` (or stdin EOF).

## 3. Live microphone

```bash
./bin/jevdive-stt.exe --stream-jsonl --model parakeet-unified-en-0.6b
# speak, then type on stdin:
#   select-model whisper-medium
#   stop
```

`--device "<name or id>"` picks an input device; without it the sidecar uses
JevDive's `microphone` setting from `~/.jevdive/config.json`, else the system
default microphone. If the microphone cannot be opened the sidecar keeps
retrying every 2 s (stderr says why) until `stop`.

## 4. `select-model` while running

While the process is up, send the line:

```
select-model nemotron-3.5-asr-streaming-0.6b
```

Expected behaviour: the utterance in progress is abandoned (no `final` for it),
the old worker is stopped, the new model is loaded (stderr logs the load and
`streaming=...`), and the next utterance prints lines with the new `model` id.
An unknown or unloadable id logs an error on stderr and the previous model stays
loaded. Audio captured during the swap is discarded.

## 5. Batch model (no streaming support): `final` still arrives

`whisper-medium` is a batch model (`capabilities.streaming: false`). Through
the streaming protocol it emits no partials and one `final` at the pause
(the recorded utterance is transcribed by the batch engine path):

```bash
( sleep 7; printf 'stop\n' ) | ./bin/jevdive-stt.exe --stream-jsonl --model whisper-medium --audio-file tests/fixtures/hello_16k.wav
```

Expected stdout (one line, no partials):

```json
{"type":"final","text":"Jev, what time is it in Melbourne?","model":"whisper-medium","t":4.30}
```

The batch path JevDive's Python engine uses for these models:

```bash
./bin/jevdive-stt.exe --transcribe-file tests/fixtures/hello_16k.wav --model whisper-medium --jsonl
echo "exit=$?"
```

Expected: one `final` JSON line on stdout, exit 0. A WAV that is not 16 kHz
mono 16-bit PCM exits 2 with an error on stderr; an unknown model id exits 2
with `model '<id>' is not installed: ...`; a failed load/transcribe exits 1.

## 6. Clean stop

After `stop` (or stdin EOF) the process closes the microphone, cancels the
decode in flight, drops the stream without finalizing, unloads the model and
waits for its `--transcribe-worker` child to exit, then exits 0. Check there is
no leftover worker:

```bash
tasklist | grep -i jevdive-stt   # expect no rows after the command returns
```

## 7. Binary size and licence

- **Size**: `build.ps1` prints the exact size after copying to
  `stt/bin/jevdive-stt.exe`. This fork builds transcribe-cpp CPU-only on
  Windows x86_64 (no Vulkan, no DLLs beside the exe) with
  `[profile.release] lto = true, codegen-units = 1, strip = true`, so it is one
  self-contained executable in the tens of MB (the static ggml CPU kernels
  dominate). Record the printed number here after building:
  `jevdive-stt.exe: <bytes> bytes (<MB>)`.
- **Licence**: MIT. This crate is a fork of Handy (cjpais/Handy, commit
  `cbde284`, v0.10.3, `src-tauri/`), MIT-licensed; the original copyright and
  permission notice is kept verbatim in `stt/LICENSE-Handy`. The bundled model
  catalog (`src/catalog/catalog.json`, from Handy's `@handy-computer/models`
  package) is MIT as well. Individual speech models carry their own licences
  (see each catalog entry's `license` field).
