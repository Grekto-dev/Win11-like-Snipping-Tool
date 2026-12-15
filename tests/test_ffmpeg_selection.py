"""Seleção do binário do FFmpeg e fallback quando um build estático não inclui PulseAudio."""
import os
import tempfile
import unittest
from unittest.mock import patch

from captura import services


def _write_exe(directory, name, body):
    path = os.path.join(directory, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write("#!/bin/sh\n" + body + "\n")
    os.chmod(path, 0o755)
    return path


def _fake_ffmpeg(directory, devices_lines):
    lines = ["Devices:", " D. = Demuxing supported", " .E = Muxing supported", " --", *devices_lines]
    escaped = "\n".join(lines).replace("'", "'\\''")
    return _write_exe(directory, "ffmpeg", f"printf '%s\\n' '{escaped}'")


class FfmpegSelectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="captura-ffsel-")
        self.addCleanup(self.tmp.cleanup)
        services._FFMPEG_INPUTS_CACHE.clear()

    def test_empty_path_returns_none(self):
        with patch.dict(os.environ, {"PATH": ""}):
            self.assertIsNone(services.ffmpeg_path())

    def test_single_candidate_is_returned_without_failing_on_nonstandard_binary(self):
        d = os.path.join(self.tmp.name, "only")
        os.makedirs(d)
        ff = _write_exe(d, "ffmpeg", "exit 1")
        with patch.dict(os.environ, {"PATH": d}):
            self.assertEqual(services.ffmpeg_path(), ff)

    def test_prefers_candidate_with_x11grab_and_pulse_over_pulseless_static_build(self):
        local_bin = os.path.join(self.tmp.name, "local")
        usr_bin = os.path.join(self.tmp.name, "usr")
        os.makedirs(local_bin)
        os.makedirs(usr_bin)
        _fake_ffmpeg(local_bin, [
            " DE alsa            ALSA audio output",
            " D  x11grab         X11 screen capture, using XCB",
        ])
        sys_ff = _fake_ffmpeg(usr_bin, [
            " DE alsa            ALSA audio output",
            " DE pulse           Pulse audio output",
            " D  x11grab         X11 screen capture, using XCB",
        ])
        with patch.dict(os.environ, {"PATH": f"{local_bin}{os.pathsep}{usr_bin}"}):
            self.assertEqual(services.ffmpeg_path(), sys_ff)

    def test_respects_path_order_when_first_candidate_supports_both(self):
        first_bin = os.path.join(self.tmp.name, "first")
        second_bin = os.path.join(self.tmp.name, "second")
        os.makedirs(first_bin)
        os.makedirs(second_bin)
        first_ff = _fake_ffmpeg(first_bin, [
            " DE pulse           Pulse audio output",
            " D  x11grab         X11 screen capture, using XCB",
        ])
        _fake_ffmpeg(second_bin, [
            " DE pulse           Pulse audio output",
            " D  x11grab         X11 screen capture, using XCB",
        ])
        with patch.dict(os.environ, {"PATH": f"{first_bin}{os.pathsep}{second_bin}"}):
            self.assertEqual(services.ffmpeg_path(), first_ff)

    def test_falls_back_to_x11grab_candidate_when_none_has_pulse(self):
        broken_bin = os.path.join(self.tmp.name, "broken")
        x11_bin = os.path.join(self.tmp.name, "x11")
        os.makedirs(broken_bin)
        os.makedirs(x11_bin)
        _fake_ffmpeg(broken_bin, [" DE alsa            ALSA audio output"])
        x11_ff = _fake_ffmpeg(x11_bin, [" D  x11grab         X11 screen capture, using XCB"])
        with patch.dict(os.environ, {"PATH": f"{broken_bin}{os.pathsep}{x11_bin}"}):
            self.assertEqual(services.ffmpeg_path(), x11_ff)

    def test_missing_audio_and_recorder_skip_pulse_when_only_ffmpeg_lacks_pulse(self):
        d = os.path.join(self.tmp.name, "nopulse")
        os.makedirs(d)
        ff = _fake_ffmpeg(d, [" D  x11grab         X11 screen capture, using XCB"])
        out = os.path.join(self.tmp.name, "out.mp4")
        with patch.dict(os.environ, {"PATH": d}), \
             patch("captura.services.pulse_sources", return_value=("mic.src", "mon.src")), \
             patch("captura.services.screen_size", return_value=(1920, 1080)):
            self.assertEqual(services.missing_audio(True, True), ["microfone", "áudio do sistema"])
            with patch("captura.services.subprocess.Popen") as popen:
                rec = services.Recorder((0, 0, 100, 100), True, True, out)
                rec.start()
                rec.close()
        cmd = popen.call_args.args[0]
        self.assertEqual(cmd[0], ff)
        self.assertNotIn("pulse", cmd)
        self.assertNotIn("mic.src", cmd)
        self.assertNotIn("mon.src", cmd)

    def test_real_system_ffmpeg_is_selected_when_present(self):
        if not os.path.exists("/usr/bin/ffmpeg"):
            self.skipTest("/usr/bin/ffmpeg ausente")
        ff = services.ffmpeg_path()
        self.assertIsNotNone(ff)
        self.assertTrue(services._ffmpeg_has_input(ff, "pulse"))
        self.assertTrue(services._ffmpeg_has_input(ff, "x11grab"))


if __name__ == "__main__":
    unittest.main()
