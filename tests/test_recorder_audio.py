"""Ligar/desligar microfone e áudio do sistema durante a gravação, com PipeWire/PulseAudio e ffmpeg reais.

Usa saídas virtuais (module-null-sink): nada toca nos alto-falantes e o microfone de verdade nunca é aberto."""
import array
import math
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from gtkapp import shared_app
from captura import services

RATE = 8000
SYS_HZ, MIC_HZ = 440, 1000


def run(*cmd):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=10)


def server_ok():
    if not all(shutil.which(x) for x in ("pactl", "paplay", "ffmpeg", "ffprobe")):
        return False
    return run("pactl", "info").returncode == 0 and services._ffmpeg_has_input(services.ffmpeg_path(), "pulse")


def power(samples, hz):
    c = 2 * math.cos(2 * math.pi * hz / RATE)
    s1 = s2 = 0
    for x in samples:
        s1, s2 = x + c * s1 - s2, s1
    return 2 * math.sqrt(max(0, s1 * s1 + s2 * s2 - c * s1 * s2)) / max(1, len(samples))


def tones(path):
    """[(potência do tom do sistema, potência do tom do microfone)] a cada 0,25 s."""
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", path, "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"],
                         capture_output=True, check=True, timeout=30).stdout
    a = array.array("h", raw)
    n = RATE // 4
    return [(power(a[i:i + n], SYS_HZ), power(a[i:i + n], MIC_HZ)) for i in range(0, len(a) - n, n)]


def states(samples, full=11580):
    """Sequência de estados estáveis (≥ 0,5 s): cada fonte em 0, 0,5 ou 1 do nível cheio. Ignora as transições."""
    def level(v):
        for target in (0, 0.5, 1):
            if abs(v - target * full) <= full * 0.15:
                return target
    out, prev = [], None
    for sample in samples:
        state = (level(sample[0]), level(sample[1]))
        if state == prev and None not in state and (not out or out[-1] != state):
            out.append(state)
        prev = state
    return out


def streams(path):
    return run("ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", path).stdout.split()


class MonitorIsNotAMicrophoneTests(unittest.TestCase):
    def test_default_source_pointing_to_a_monitor_means_no_microphone(self):
        answers = {"get-default-source": "saida.monitor\n", "get-default-sink": "saida\n"}
        with patch("captura.services.subprocess.run",
                   side_effect=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, answers[cmd[1]], "")):
            self.assertEqual(services.pulse_sources(), (None, "saida.monitor"))


@unittest.skipUnless(server_ok(), "precisa de PulseAudio/PipeWire, ffmpeg com pulse, pactl e paplay")
class LiveAudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shared_app()
        tag = f"capttest{os.getpid()}"
        cls.sink, cls.micsink, cls.mic = f"{tag}_sys", f"{tag}_micsink", f"{tag}_mic"
        cls.modules, cls.players = [], []
        cls.addClassCleanup(cls._cleanup)
        for args in (("module-null-sink", f"sink_name={cls.sink}"), ("module-null-sink", f"sink_name={cls.micsink}"),
                     ("module-remap-source", f"master={cls.micsink}.monitor", f"source_name={cls.mic}")):
            r = run("pactl", "load-module", *args)
            if r.returncode:
                raise unittest.SkipTest("não foi possível criar saídas virtuais: " + r.stderr)
            cls.modules.append(r.stdout.strip())
        for sink, hz in ((cls.sink, SYS_HZ), (cls.micsink, MIC_HZ)):
            gen = subprocess.Popen(["ffmpeg", "-loglevel", "quiet", "-re", "-f", "lavfi", "-i", f"sine=f={hz}:r=48000,volume=4",
                                    "-ac", "2", "-f", "s16le", "-"], stdout=subprocess.PIPE)
            play = subprocess.Popen(["paplay", "--raw", "--format=s16le", "--rate=48000", "--channels=2", "-d", sink],
                                    stdin=gen.stdout)
            cls.players += [gen, play]
        time.sleep(1)

    @classmethod
    def _cleanup(cls):
        for p in cls.players:
            p.kill()
            p.wait()
            if p.stdout:
                p.stdout.close()
        for module in reversed(cls.modules):
            run("pactl", "unload-module", module)

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.out = os.path.join(d.name, "g.mp4")
        p = patch("captura.services.pulse_sources", return_value=(self.mic, self.sink + ".monitor"))
        p.start()
        self.addCleanup(p.stop)

    def record(self, mic, sysa):
        r = services.Recorder((0, 0, 160, 120), mic, sysa, self.out)
        self.addCleanup(r.close)
        self.addCleanup(r._halt)
        r.start()
        time.sleep(1.5)
        return r

    def source_of_mic(self, r):
        index = services._source_output(r.proc.pid, "captura-mic")
        names = {l.split()[0]: l.split()[1] for l in run("pactl", "list", "short", "sources").stdout.splitlines()}
        for line in run("pactl", "list", "short", "source-outputs").stdout.splitlines():
            if line.split()[0] == index:
                return names[line.split()[1]]

    def test_toggle_both_sources_while_recording(self):
        r = self.record(mic=False, sysa=True)
        self.assertEqual(self.source_of_mic(r), self.sink + ".monitor", "microfone desligado não é aberto")
        self.assertTrue(r.set_audio("mic", True))
        self.assertEqual(self.source_of_mic(r), self.mic)
        time.sleep(1.5)
        self.assertTrue(r.set_audio("sys", False))
        time.sleep(1.5)
        self.assertTrue(r.set_audio("mic", False))
        self.assertEqual(self.source_of_mic(r), self.sink + ".monitor")
        time.sleep(1.5)
        self.assertTrue(r.alive(), r.error_text())
        self.assertTrue(r.stop(), r.failure)
        self.assertEqual(r.error_text(), "")
        # sistema → as duas a 50 % → só microfone → silêncio
        self.assertEqual(states(tones(self.out)), [(1, 0), (0.5, 0.5), (0, 1), (0, 0)])

    def test_nothing_enabled_leaves_no_audio_track(self):
        r = self.record(mic=False, sysa=False)
        self.assertTrue(r.stop(), r.failure)
        self.assertEqual(streams(self.out), ["video"])
        self.assertEqual(os.listdir(os.path.dirname(self.out)), ["g.mp4"])

    def test_enabled_midway_from_silence(self):
        r = self.record(mic=False, sysa=False)
        self.assertTrue(r.set_audio("sys", True))
        time.sleep(1.5)
        self.assertTrue(r.stop(), r.failure)
        self.assertEqual(sorted(streams(self.out)), ["audio", "video"])
        self.assertEqual(states(tones(self.out))[-1], (1, 0))

    def test_enabling_only_the_microphone_never_records_system_audio(self):
        r = self.record(mic=False, sysa=False)
        self.assertTrue(r.set_audio("mic", True))
        time.sleep(1.5)
        self.assertTrue(r.stop(), r.failure)
        t = tones(self.out)
        self.assertLess(max(s for s, _m in t), 300)        # a entrada estacionada no monitor nunca vaza
        self.assertEqual(states(t)[-1], (0, 1))

    def test_toggle_while_paused_applies_to_the_next_segment(self):
        r = self.record(mic=False, sysa=True)
        self.assertTrue(r.pause())
        self.assertTrue(r.set_audio("mic", True))
        self.assertTrue(r.set_audio("sys", False))
        self.assertTrue(r.resume())
        time.sleep(1.5)
        self.assertEqual(self.source_of_mic(r), self.mic)
        self.assertTrue(r.stop(), r.failure)
        self.assertEqual(states(tones(self.out)), [(1, 0), (0, 1)])

    def test_toggle_works_when_recording_bar_is_excluded_from_the_video(self):
        r = services.Recorder((0, 0, 160, 120), False, True, self.out)
        self.addCleanup(r.close)
        self.addCleanup(r._halt)
        with patch.object(r, "_use_clean_grab", return_value=True):
            r.bar_xid = 1                                  # janela inexistente: o ajudante só captura a tela
            r.start()
            time.sleep(1.5)
            self.assertTrue(r.set_audio("mic", True))
            time.sleep(1.5)
            self.assertTrue(r.stop(), r.failure + r.error_text())
        t = tones(self.out)
        self.assertGreater(t[-3][1], 2000)


if __name__ == "__main__":
    unittest.main()
