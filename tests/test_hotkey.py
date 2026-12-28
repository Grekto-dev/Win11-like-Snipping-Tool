"""Atalhos de captura com um menu aberto em outro programa (menu GTK real, XTEST, servidor X real)."""
import os
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from gtkapp import shared_app
from gi.repository import GLib

from captura import grab, hotkey, x11_menu
from captura.overlay import Overlay

try:
    from Xlib import X, XK, display
    from Xlib.ext import xtest
except ImportError:
    display = None

MENU_APP = """
import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, GLib, Gdk
w = Gtk.Window(); w.set_default_size(400, 250); w.move(50, 50)
m = Gtk.Menu()
for text in ('Abrir', 'Salvar', 'Sair'):
    m.append(Gtk.MenuItem(label=text))
m.show_all(); w.show_all()
GLib.timeout_add(500, lambda: m.popup_at_widget(w, Gdk.Gravity.CENTER, Gdk.Gravity.NORTH_WEST, None) or False)
m.connect('map', lambda *_: GLib.timeout_add(300, lambda: print('aberto', flush=True) or False))
Gtk.main()
"""


def pump(seconds):
    end = time.monotonic() + seconds
    context = GLib.MainContext.default()
    while time.monotonic() < end:
        context.iteration(False)
        time.sleep(0.005)


class BindingTests(unittest.TestCase):
    def test_binding_text_becomes_modifiers_and_key(self):
        self.assertEqual(hotkey.parse_binding("Print"), (0, "Print"))
        self.assertEqual(hotkey.parse_binding("<Super><Shift>s"), (hotkey.SUPER | hotkey.SHIFT, "s"))
        self.assertEqual(hotkey.parse_binding("<Primary><Alt>a"), (hotkey.CONTROL | hotkey.ALT, "a"))
        for text in ("", "<Hyper>a", "<Super"):
            self.assertIsNone(hotkey.parse_binding(text))

    def test_only_commands_of_this_app_are_watched(self):
        self.assertTrue(hotkey.is_capture_command("/home/u/.local/bin/captura --capture"))
        self.assertTrue(hotkey.is_capture_command("captura --snip"))
        for command in ("tux-manager", "gnome-screenshot -a", "sh -c captura", "", "'aberto"):
            self.assertFalse(hotkey.is_capture_command(command), command)

    def test_autostart_disabled_by_the_user_is_respected(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, clear=False), \
                patch("captura.hotkey.GLib.get_user_config_dir", return_value=d), \
                patch("captura.hotkey.cinnamon_bindings", return_value=[("Print", "captura")]), \
                patch("captura.hotkey.subprocess.Popen") as popen:
            os.environ.pop("CAPTURA_NO_HOTKEY", None)
            os.makedirs(os.path.join(d, "autostart"))
            with open(os.path.join(d, "autostart", hotkey.AUTOSTART), "w") as f:
                f.write("[Desktop Entry]\nX-GNOME-Autostart-enabled=false\n")
            self.assertFalse(hotkey.ensure_running())
            popen.assert_not_called()


@unittest.skipUnless(display and os.environ.get("DISPLAY"), "precisa de X11 e python-xlib")
class OpenMenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shared_app()

    def setUp(self):
        self.d = display.Display()
        self.addCleanup(self.d.close)
        self.ran = []
        self.watcher = hotkey.Watcher(bindings=lambda: [("Print", "captura --capture")], run=self.ran.append)
        self.addCleanup(self.watcher.x.XCloseDisplay, self.watcher.display)

    def open_menu(self):
        app = subprocess.Popen([sys.executable, "-c", MENU_APP], stdout=subprocess.PIPE, text=True,
                               stderr=subprocess.DEVNULL)

        def close():
            app.kill()
            app.wait()
            app.stdout.close()
            pump(0.3)
        self.addCleanup(close)
        self.assertEqual(app.stdout.readline().strip(), "aberto")

    def press(self, name):
        code = self.d.keysym_to_keycode(XK.string_to_keysym(name))
        for kind in (X.KeyPress, X.KeyRelease):
            xtest.fake_input(self.d, kind, code)
            self.d.sync()
            time.sleep(0.05)
        time.sleep(0.1)
        self.watcher.dispatch()

    def keyboard_taken(self):
        root = self.d.screen().root
        status = root.grab_keyboard(False, X.GrabModeAsync, X.GrabModeAsync, X.CurrentTime)
        self.d.ungrab_keyboard(X.CurrentTime)
        self.d.sync()
        return status != X.GrabSuccess

    def test_without_a_menu_the_watcher_does_nothing(self):
        self.press("Print")
        self.assertEqual(self.ran, [])

    def test_with_a_menu_only_the_shortcut_runs_the_command(self):
        self.open_menu()
        self.assertTrue(self.keyboard_taken(), "o menu deveria prender o teclado")
        self.press("a")
        self.assertEqual(self.ran, [])
        self.press("Print")
        self.assertEqual(self.ran, ["captura --capture"])

    def test_overlay_closes_the_menu_and_gets_the_input(self):
        self.open_menu()
        overlay = Overlay(grab.grab_screen(), lambda *a: None, "snip")
        self.addCleanup(overlay.destroy)
        overlay.present_grabbed()
        pump(1.5)
        self.assertFalse(x11_menu.menu_open())
        self.assertTrue(self.keyboard_taken(), "o overlay deveria ter o teclado")
        self.assertTrue(overlay.get_display().device_is_grabbed(overlay.get_display().get_default_seat().get_pointer()))


if __name__ == "__main__":
    unittest.main()
