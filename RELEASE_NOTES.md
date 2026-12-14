# Win11-like Snipping Tool for Linux 1.2.2

## Fixed: screenshot and recording modes

- The overlay now highlights only the active mode. Switching to **Screen recording** clears the **Screenshot** highlight, and switching back clears the recording highlight.
- Capture shortcuts and `captura --capture` open in **Screenshot** mode, even if the last session was a recording. You can still select recording explicitly in the app or open it with `captura --record`.

## Install or update

```bash
sudo apt install ./captura_1.2.2_all.deb
```

Verify the download with:

```bash
sha256sum -c captura_1.2.2_all.deb.sha256
```
