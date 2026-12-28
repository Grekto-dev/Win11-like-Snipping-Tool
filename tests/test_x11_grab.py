"""Testes da exclusão da barra de gravação (XComposite/XShm e posicionamento sem compositor)."""
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk

from captura import services, theme, x11_grab
from captura.app import RecordingBar


def _fd_count():
    return len(os.listdir("/proc/self/fd"))


class X11GrabSelectionTests(unittest.TestCase):
    def test_rects_overlap_respects_shadow_pad(self):
        self.assertTrue(x11_grab.rects_overlap((0, 0, 100, 100), (50, 50, 20, 20), pad=0))
        self.assertFalse(x11_grab.rects_overlap((0, 0, 100, 100), (110, 0, 20, 20), pad=0))
        self.assertTrue(x11_grab.rects_overlap((0, 0, 100, 100), (110, 0, 20, 20), pad=24))
        self.assertFalse(x11_grab.rects_overlap((0, 0, 100, 100), (125, 0, 20, 20), pad=24))

    def test_bar_position_keeps_top_center_when_compositor_active(self):
        with patch("captura.app.x11_grab.can_exclude_windows", return_value=True):
            pos = RecordingBar._bar_position((0, 0, 1920, 1080), (0, 0, 1920, 1080))
        self.assertEqual(pos, ((1920 - RecordingBar.W) // 2, 13))

    def test_bar_position_moves_outside_region_without_compositor(self):
        with patch("captura.app.x11_grab.can_exclude_windows", return_value=False), \
             patch("captura.app.grab.monitors", return_value=[(0, 0, 1920, 1080)]):
            pos = RecordingBar._bar_position((0, 0, 1920, 400), (0, 0, 1920, 1080))
        self.assertFalse(x11_grab.rects_overlap((*pos, RecordingBar.W, RecordingBar.H), (0, 0, 1920, 400), pad=2))
        self.assertEqual(pos[1], 408)

    def test_bar_position_uses_other_monitor_when_first_is_fullscreen_without_compositor(self):
        mons = [(0, 0, 1920, 1080), (1920, 0, 1920, 1080)]
        with patch("captura.app.x11_grab.can_exclude_windows", return_value=False), \
             patch("captura.app.grab.monitors", return_value=mons):
            pos = RecordingBar._bar_position((0, 0, 1920, 1080), mons[0])
        self.assertGreaterEqual(pos[0], 1920)
        self.assertFalse(x11_grab.rects_overlap((*pos, RecordingBar.W, RecordingBar.H), (0, 0, 1920, 1080), pad=2))

    def test_recorder_uses_x11grab_when_bar_does_not_overlap(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "clip.mp4")
            with patch("captura.services.screen_size", return_value=(1920, 1080)), \
                 patch("captura.services.ffmpeg_path", return_value="/usr/bin/ffmpeg"), \
                 patch("captura.services.x11_grab.can_exclude_windows", return_value=True), \
                 patch("captura.services.subprocess.Popen") as popen:
                rec = services.Recorder((0, 200, 400, 300), False, False, out,
                                        exclude_xids=(123,), bar_xid=123, bar_rect=(800, 13, 258, 48))
                rec.start()
                rec.close()
        cmd = popen.call_args.args[0]
        self.assertIn("x11grab", cmd)
        self.assertNotIn("rawvideo", cmd)

    def test_recorder_uses_clean_grab_and_closes_fds_when_overlapping(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "clip.mp4")
            before = _fd_count()
            with patch("captura.services.screen_size", return_value=(1920, 1080)), \
                 patch("captura.services.pulse_sources", return_value=(None, None)), \
                 patch("captura.services.ffmpeg_path", return_value="/usr/bin/ffmpeg"), \
                 patch("captura.services.x11_grab.can_exclude_windows", return_value=True), \
                 patch("captura.services.subprocess.Popen") as popen:
                rec = services.Recorder((0, 0, 1920, 1080), False, False, out,
                                        exclude_xids=(123, 456), bar_xid=123, bar_rect=(800, 13, 258, 48))
                rec.start()
                self.assertEqual(popen.call_count, 2)
                grab_cmd = popen.call_args_list[0].args[0]
                ff_cmd = popen.call_args_list[1].args[0]
                self.assertIn(x11_grab.__file__, grab_cmd)
                self.assertIn("rawvideo", ff_cmd)
                self.assertNotIn("x11grab", ff_cmd)
                rec.proc = None
                rec.grab_proc = None
                rec.close()
            self.assertLessEqual(_fd_count() - before, 1)


@unittest.skipUnless(
    os.environ.get("DISPLAY") and shutil.which("ffmpeg") and x11_grab.can_exclude_windows(),
    "precisa de X11 com compositor ativo e ffmpeg",
)
class RealCompositedExclusionTests(unittest.TestCase):
    def test_recording_excludes_overlapping_recording_bar(self):
        from gi.repository import GdkPixbuf

        theme.apply()
        # Janela azul brilhante (#0066ff) sob a posição onde a barra de gravação vai aparecer
        bg = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        bg.set_decorated(False)
        bg.set_keep_above(False)
        bg.set_default_size(400, 160)
        da = Gtk.DrawingArea()

        def draw(_w, cr):
            cr.set_source_rgb(0.0, 0.4, 1.0)
            cr.paint()
            return False

        da.connect("draw", draw)
        bg.add(da)
        bg.move(100, 100)
        bg.show_all()

        bar = RecordingBar(lambda: None, lambda: None, (100, 100, 400, 160))
        bar.move(170, 150)  # diretamente dentro da janela azul gravada

        end = time.monotonic() + 0.5
        while time.monotonic() < end:
            GLib.MainContext.default().iteration(False)
            time.sleep(0.01)

        self.addCleanup(bg.destroy)
        self.addCleanup(bar.close_bar)

        scale = bg.get_scale_factor()
        bx, by = bar.get_position()
        bar_xid = bar.get_window().get_xid()
        bar_rect = (bx * scale, by * scale, bar.W * scale, bar.H * scale)
        region = (100 * scale, 100 * scale, 400 * scale, 160 * scale)

        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "clean.mp4")
            png = os.path.join(d, "frame.png")
            rec = services.Recorder(region, False, False, out,
                                    exclude_xids=(bar_xid,), bar_xid=bar_xid, bar_rect=bar_rect)
            rec.start()
            t0 = time.monotonic()
            while time.monotonic() - t0 < 1.5:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.02)
            self.assertTrue(rec.stop(), rec.failure)
            rec.close()
            subprocess.run([services.ffmpeg_path(), "-y", "-v", "error", "-ss", "0.6", "-i", out,
                            "-frames:v", "1", png], check=True)
            pb = GdkPixbuf.Pixbuf.new_from_file(png)
            px = pb.get_pixels()
            rs = pb.get_rowstride()
            nc = pb.get_n_channels()
            # Ponto no centro onde a RecordingBar estava posicionada: (170 + 129 - 100, 150 + 24 - 100) = (199, 74)
            cx = (170 + bar.W // 2 - 100) * scale
            cy = (150 + bar.H // 2 - 100) * scale
            off = cy * rs + cx * nc
            r, g, b = px[off], px[off + 1], px[off + 2]
            # A cor de fundo azul (#0066ff) deve aparecer em vez da barra
            self.assertLess(r, 40, f"RecordingBar apareceu no vídeo: RGB={(r, g, b)}")
            self.assertGreater(b, 200, f"RecordingBar apareceu no vídeo: RGB={(r, g, b)}")


if __name__ == "__main__":
    unittest.main()
