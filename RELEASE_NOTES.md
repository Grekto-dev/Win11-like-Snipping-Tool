# Win11-like Snipping Tool for Linux 1.3.0

## New: switch microphone and computer audio while recording

- The two audio icons in the recording bar are now buttons. Changes apply immediately, without interrupting the video, and also while paused.
- A microphone that is switched off is not opened.
- A choice made during a recording applies to that recording only.
- If no source was ever switched on, the file has no audio track, as before.

## Fixed

- The capture shortcuts now work while another application has a menu open (tested with GTK, Qt and Chrome menus). The screen is captured with the menu on it, then the menu is closed with Esc so that you can select. A small background process (`captura-hotkey`, started at login on Cinnamon, listed in Startup Applications) provides this: it only acts when a capture shortcut is pressed while a menu is open, and it does not record or forward keys.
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
