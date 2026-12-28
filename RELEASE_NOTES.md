# Win11-like Snipping Tool for Linux 1.3.0

## New: switch microphone and computer audio while recording

- The two audio icons in the recording bar are now buttons. Changes apply immediately, without interrupting the video, and also while paused.
- A microphone that is switched off is not opened.
- A choice made during a recording applies to that recording only.
- If no source was ever switched on, the file has no audio track, as before.

## Fixed

- With no microphone connected, PipeWire reports the speaker monitor as the default source. It is no longer treated as a microphone, so "microphone" can no longer record the computer's audio. The button is disabled instead.
- Recordings with audio now lose less of the video at the start.

## Install or update

```bash
sudo apt install ./captura_1.3.0_all.deb
```

Verify the download with:

```bash
sha256sum -c captura_1.3.0_all.deb.sha256
```
