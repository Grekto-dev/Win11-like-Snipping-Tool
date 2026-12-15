# Win11-like Snipping Tool for Linux 1.2.3

## Fixed: screen recording with custom or static FFmpeg builds

- When multiple `ffmpeg` binaries exist in `PATH` (for example, a static build without PulseAudio in `~/.local/bin/ffmpeg` ahead of `/usr/bin/ffmpeg`), screen recording now prefers an `ffmpeg` build that supports both `x11grab` and `pulse` audio input instead of failing with `Unknown input format: 'pulse'`.
- If the only `ffmpeg` available on the system was built without `pulse` support, recording with microphone or system audio enabled warns about the unavailable audio input and falls back cleanly to video-only recording.

## Install or update

```bash
sudo apt install ./captura_1.2.3_all.deb
```

Verify the download with:

```bash
sha256sum -c captura_1.2.3_all.deb.sha256
```
