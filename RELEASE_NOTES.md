# Win11-like Snipping Tool for Linux 1.2.4

## Fixed: exclude the recording bar from screen recordings

- On composited X11 desktops (such as Cinnamon/Muffin, GNOME X11, XFCE and KDE X11), screen recordings whose region overlaps the floating recording bar now re-composite the small area underneath the bar from the underlying window pixmaps (`XShm` + `XComposite` + `XRender` + `XFixes`), keeping the recording bar and its timer visible on screen without appearing in the recorded video.
- On non-composited X11 sessions, the recording bar automatically moves outside the recorded region whenever space is available on the monitor or on another display.

## Install or update

```bash
sudo apt install ./captura_1.2.4_all.deb
```

Verify the download with:

```bash
sha256sum -c captura_1.2.4_all.deb.sha256
```
