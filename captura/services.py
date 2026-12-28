"""Salvar, copiar, notificar, OCR, gravação — operações de apoio da aplicação."""
import ctypes
import datetime
import functools
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gtk, Gdk, GdkPixbuf, GLib

from . import i18n, x11_grab
from .config import settings


def timestamp_name(prefix="Captura de tela", ext="png"):
    return f"{prefix} {datetime.datetime.now():%Y-%m-%d %H%M%S}.{ext}"


def surface_to_pixbuf(surface):
    return Gdk.pixbuf_get_from_surface(surface, 0, 0, surface.get_width(), surface.get_height())


def save_surface(surface, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    pb = surface_to_pixbuf(surface)
    if ext in ("jpg", "jpeg"):
        pb = pb.composite_color_simple(pb.get_width(), pb.get_height(), GdkPixbuf.InterpType.NEAREST, 255, 1, 0xffffffff, 0xffffffff)
        pb.savev(path, "jpeg", ["quality"], ["92"])
    elif ext == "bmp":
        pb.savev(path, "bmp", [], [])
    elif ext == "gif":
        pb.savev(path, "png", [], [])
    else:
        pb.savev(path, "png", [], [])


def unique_path(directory, name):
    p = os.path.join(directory, name)
    if not os.path.exists(p):
        return p
    stem, ext = os.path.splitext(name)
    i = 2
    while os.path.exists(os.path.join(directory, f"{stem} ({i}){ext}")):
        i += 1
    return os.path.join(directory, f"{stem} ({i}){ext}")


def autosave(surface, force=False):
    """Salva a captura original na pasta configurada. Devolve o caminho ou None.

    `force` salva mesmo com o salvamento automático desligado (opção "Apenas salvar"); aí None significa falha."""
    if not (force or settings["shot_autosave"]):
        return None
    try:
        p = unique_path(settings.shot_directory, timestamp_name())
        save_surface(surface, p)
        return p
    except Exception as e:
        print("falha ao salvar automaticamente:", e)
        return None


_clipboard_keep = []


PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _saved_png(path):
    """Bytes da captura já salva, se `path` for um PNG que ainda existe; senão None."""
    if not path:
        return None
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    return data if data.startswith(PNG_MAGIC) else None


def copy_surface(surface, path=None):
    """Copia a imagem para a área de transferência.

    `path` é a captura já salva em PNG com este mesmo conteúdo. Com ele, a cópia oferece a imagem e também esse arquivo
    (text/uri-list): programas que perguntam primeiro por arquivos (PhotoCraft) falham quando o gerenciador do Cinnamon
    responde por um formato que não guardou. Sem arquivo vai só a imagem: uma lista de arquivos vazia fazia os navegadores
    entregarem texto, e não a imagem, aos sites."""
    pb = surface_to_pixbuf(surface)
    cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    png = _saved_png(path)
    if png is None:
        cb.set_image(pb)
        cb.store()
        _clipboard_keep[:] = [pb]
        return
    uri = GLib.filename_to_uri(os.path.abspath(path))
    if not _offer_on_clipboard([("image/png", "image/png", png),
                                ("text/uri-list", "text/uri-list", (uri + "\r\n").encode("utf-8"))]):
        raise RuntimeError(i18n.tr("Não foi possível copiar a captura para a área de transferência."))
    cb.set_can_store(None)
    cb.store()                                    # entrega os dois formatos ao gerenciador: sobrevivem ao fechamento do app
    _clipboard_keep[:] = [pb]


_selection_owner = None


def _offer_on_clipboard(formats):
    """Torna-se dono da área de transferência oferecendo `formats` = [(alvo, tipo, bytes)] enquanto nada mais for copiado.

    Gtk.Clipboard.set_with_data não existe no PyGObject: um Gtk.Invisible faz o papel de dono da seleção."""
    global _selection_owner
    if _selection_owner is None:
        owner = Gtk.Invisible()
        owner.realize()

        def selection_get(widget, data, info, _time):
            _target, kind, payload = widget.offered[info]
            data.set(Gdk.Atom.intern(kind, False), 8, payload)
        owner.connect("selection-get", selection_get)
        _selection_owner = owner
    _selection_owner.offered = list(formats)
    Gtk.selection_clear_targets(_selection_owner, Gdk.SELECTION_CLIPBOARD)
    for info, (target, _kind, _payload) in enumerate(formats):
        Gtk.selection_add_target(_selection_owner, Gdk.SELECTION_CLIPBOARD, Gdk.Atom.intern(target, False), info)
    return Gtk.selection_owner_set(_selection_owner, Gdk.SELECTION_CLIPBOARD, Gdk.CURRENT_TIME)


def copy_file(path):
    """Coloca o arquivo (não o conteúdo) na área de transferência, como o gerenciador de arquivos faz ao copiar."""
    uri = GLib.filename_to_uri(os.path.abspath(path))
    _offer_on_clipboard([("x-special/gnome-copied-files", "x-special/gnome-copied-files", ("copy\n" + uri).encode("utf-8")),
                         ("text/uri-list", "text/uri-list", (uri + "\r\n").encode("utf-8"))])


def copy_html_table(html, text):
    """Coloca a tabela como text/html + texto simples (colar em planilhas/editores)."""
    plain = text.encode("utf-8")
    _offer_on_clipboard([("text/html", "text/html", html.encode("utf-8")), ("UTF8_STRING", "UTF8_STRING", plain),
                         ("text/plain;charset=utf-8", "text/plain;charset=utf-8", plain), ("TEXT", "UTF8_STRING", plain)])


BING_UPLOAD = "https://www.bing.com/images/search?view=detailv2&iss=sbiupload&FORM=SBIHMP&sbisrc=ImgDropper&idpbck=1"


def visual_search_page(surface):
    """Cria um HTML temporário com um formulário que envia a imagem (PNG em base64) ao Bing assim que abre no navegador."""
    import base64
    pb = surface_to_pixbuf(surface)
    ok, data = pb.save_to_bufferv("png", [], [])
    if not ok:
        raise RuntimeError(i18n.tr("Falha ao codificar a imagem."))
    d = tempfile.mkdtemp(prefix="captura-bing-")
    path = os.path.join(d, "pesquisa-visual.html")
    html = ('<!doctype html><meta charset="utf-8"><title>Bing</title><body onload="document.forms[0].submit()">'
            '<form method="post" action="%s" enctype="multipart/form-data"><input type="hidden" name="imageBin" value="%s"></form>'
            '<noscript><button form="x">JavaScript necessário</button></noscript></body>' % (BING_UPLOAD, base64.b64encode(bytes(data)).decode()))
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    os.chmod(path, 0o600)

    def cleanup():                                                   # a página já foi lida pelo navegador
        shutil.rmtree(d, ignore_errors=True)
        return False
    GLib.timeout_add_seconds(120, cleanup)
    return path


def copy_text(text):
    cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    cb.set_text(text, -1)
    cb.store()


# ------------------------------------------------------------------ notificações
_notify = None
_toasts = []


def notify(title, body, icon=None, actions=None):
    """Notificação do sistema (libnotify). actions = [(id, rótulo, callback)]."""
    try:
        gi.require_version("Notify", "0.7")
        from gi.repository import Notify
        global _notify
        if _notify is None:
            Notify.init(i18n.tr("Ferramenta de Captura"))
            _notify = Notify
        Notify.set_app_name(i18n.tr("Ferramenta de Captura"))          # segue o idioma escolhido, mesmo depois de trocar
        n = Notify.Notification.new(i18n.tr(title), i18n.tr(body), icon or "camera-photo")
        for aid, label, cb in actions or []:
            n.add_action(aid, i18n.tr(label), lambda _n, _a, cb=cb: cb())
        n.set_hint("desktop-entry", GLib.Variant("s", "captura"))
        n.show()
        _toasts.append(n)
        del _toasts[:-4]
    except Exception as e:
        print("notificação indisponível:", e)


# ------------------------------------------------------------------ OCR
def ocr_available():
    return shutil.which("tesseract") is not None


_ocr_langs = None


def ocr_languages():
    """Idiomas instalados do Tesseract (consultado uma vez por execução: cada consulta custava um processo novo)."""
    global _ocr_langs
    if _ocr_langs is None:
        try:
            out = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, timeout=5).stdout.split()[1:]
            _ocr_langs = [l for l in out if l != "osd"]
        except Exception:
            return []
    return list(_ocr_langs)


def ocr_language_spec():
    """Idiomas usados no reconhecimento, no formato do Tesseract ("por+eng"); "" se nenhum pacote estiver instalado."""
    langs = ocr_languages()
    return "+".join([l for l in ("por", "eng") if l in langs] or langs[:1])


def ocr_pixbuf(pb):
    """Auxiliary plain-text command: retain the published PSM 6 text formatting."""
    langs = ocr_language_spec()
    with tempfile.TemporaryDirectory() as directory:
        src = os.path.join(directory, "in.png")
        width, height = pb.get_width(), pb.get_height()
        if max(width, height) < 1200:
            pb = pb.scale_simple(width * 2, height * 2, GdkPixbuf.InterpType.BILINEAR)
        pb.savev(src, "png", [], [])
        cmd = ["tesseract", src, "stdout", "--psm", "6"]
        if langs:
            cmd += ["-l", langs]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=300, check=True,
                                env=dict(os.environ, OMP_THREAD_LIMIT="1", OMP_NUM_THREADS="1"))
        return result.stdout.strip()


# ------------------------------------------------------------------ editores externos
EXTERNAL_EDITORS = [("gimp", "GIMP"), ("pinta", "Pinta"), ("krita", "Krita"), ("kolourpaint", "KolourPaint"),
                    ("mypaint", "MyPaint"), ("drawing", "Drawing")]


def external_editor():
    for cmd, label in EXTERNAL_EDITORS:
        if shutil.which(cmd):
            return cmd, label
    return None, None


# ------------------------------------------------------------------ gravação
MIN_REC_SIDE = 2                    # lado mínimo (px) de uma região gravável; o x11grab/libx264 exigem pares ≥ 2


_FFMPEG_INPUTS_CACHE = {}


def _ffmpeg_candidates():
    """Executáveis `ffmpeg` no PATH, na ordem em que aparecem (sem repetir o mesmo arquivo real)."""
    seen = set()
    out = []
    for d in os.environ.get("PATH", os.defpath).split(os.pathsep):
        if not d:
            continue
        p = os.path.join(d, "ffmpeg")
        if os.path.isdir(p) or not os.access(p, os.F_OK | os.X_OK):
            continue
        try:
            real = os.path.realpath(p)
        except OSError:
            real = p
        if real not in seen:
            seen.add(real)
            out.append(p)
    return out


def _ffmpeg_input_devices(path):
    """Conjunto de dispositivos de entrada (`D`) em `ffmpeg -devices`, ou None se não der para consultar."""
    try:
        real = os.path.realpath(path)
        st = os.stat(real)
        key = (real, st.st_mtime_ns, st.st_size)
    except OSError:
        return None
    cached = _FFMPEG_INPUTS_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        r = subprocess.run([path, "-hide_banner", "-devices"], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    inputs = set()
    in_table = False
    for line in r.stdout.splitlines():
        s = line.strip()
        if not in_table:
            if s and set(s) == {"-"}:
                in_table = True
            continue
        parts = s.split(None, 2)
        if len(parts) >= 2 and "D" in parts[0]:
            inputs.update(parts[1].split(","))
    if not in_table:
        return None
    res = frozenset(inputs)
    _FFMPEG_INPUTS_CACHE[key] = res
    return res


def _ffmpeg_has_input(path, name):
    """True se `path` suporta o formato de entrada `name`; desconhecido → True para não quebrar mocks/wrappers."""
    if not path:
        return False
    inputs = _ffmpeg_input_devices(path)
    return True if inputs is None else name in inputs


def ffmpeg_path():
    candidates = _ffmpeg_candidates()
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    with_x11 = None
    for p in candidates:
        inputs = _ffmpeg_input_devices(p)
        if inputs is None:
            continue
        if "x11grab" in inputs:
            if "pulse" in inputs:
                return p
            if with_x11 is None:
                with_x11 = p
    return with_x11 or candidates[0]


AUDIO_APP = "captura"                                   # nome do app nos fluxos de gravação (mixer do sistema)


def _stream_name(kind):
    return f"{AUDIO_APP}-{kind}"


def pulse_sources():
    """(microfone padrão, monitor do sistema) via pactl; (None, None) se o PulseAudio/PipeWire não responder.

    Sem microfone utilizável o PipeWire elege o monitor da saída como fonte padrão: isso não é um microfone."""
    mic = mon = None
    try:
        mic = subprocess.run(["pactl", "get-default-source"], capture_output=True, text=True, timeout=3).stdout.strip() or None
        if mic and mic.endswith(".monitor"):
            mic = None
        sink = subprocess.run(["pactl", "get-default-sink"], capture_output=True, text=True, timeout=3).stdout.strip()
        if sink:
            mon = sink + ".monitor"
    except Exception:
        pass
    return mic, mon


def missing_audio(mic, system_audio):
    """Áudios pedidos sem fonte disponível (rótulos para o aviso). Lista vazia = nada faltando."""
    if not (mic or system_audio):
        return []
    ff = ffmpeg_path()
    if ff and not _ffmpeg_has_input(ff, "pulse"):
        mic_src = mon_src = None
    else:
        mic_src, mon_src = pulse_sources()
    out = []
    if mic and not mic_src:
        out.append("microfone")
    if system_audio and not mon_src:
        out.append("áudio do sistema")
    return out


def _source_output(pid, name):
    """Índice do fluxo de gravação `name` aberto pelo processo `pid`; None se não houver."""
    try:
        out = subprocess.run(["pactl", "list", "source-outputs"], capture_output=True, text=True, timeout=3,
                             env=dict(os.environ, LC_ALL="C")).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for block in out.split("Source Output #")[1:]:
        if f'application.process.id = "{pid}"' in block and f'media.name = "{name}"' in block:
            return block.split(None, 1)[0]
    return None


def _move_source_output(index, source):
    try:
        return subprocess.run(["pactl", "move-source-output", index, source], capture_output=True,
                              timeout=3).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def screen_size():
    """Tamanho do desktop inteiro (todas as telas) em pixels; None sem display."""
    try:
        root = Gdk.get_default_root_window()
        _x, _y, w, h = root.get_geometry()
        scale = root.get_scale_factor()
        w, h = w * scale, h * scale
    except Exception:
        return None
    return (w, h) if w > 0 and h > 0 else None


def clip_region(rect, screen=None):
    """Área gravável (x, y, w, h): recortada ao desktop e com lados pares ≥ MIN_REC_SIDE. None se não sobra nada."""
    x, y, w, h = [int(v) for v in rect]
    if w < 0:
        x, w = x + w, -w
    if h < 0:
        y, h = y + h, -h
    if screen is not None:
        sw, sh = screen
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(sw, x + w), min(sh, y + h)
        x, y, w, h = x0, y0, x1 - x0, y1 - y0
    w -= w % 2
    h -= h % 2
    if w < MIN_REC_SIDE or h < MIN_REC_SIDE:
        return None
    return x, y, w, h


def playable(path):
    """True se o arquivo existe, não está vazio e o ffprobe lê uma duração > 0 (trecho interrompido → False)."""
    try:
        if os.path.getsize(path) <= 0:
            return False
    except OSError:
        return False
    probe = shutil.which("ffprobe")
    if probe is None:
        return True
    try:
        r = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                           capture_output=True, text=True, timeout=30)
        return r.returncode == 0 and float(r.stdout.strip()) > 0
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def _rm(path):
    try:
        os.remove(path)
    except OSError:
        pass


_PR_SET_PDEATHSIG = 1
try:
    _prctl = ctypes.CDLL(None, use_errno=True).prctl
except (OSError, AttributeError):
    _prctl = None


def _ffmpeg_preexec(parent_pid):
    """Roda no filho antes do exec do ffmpeg: se o app morrer (inclusive kill -9), o kernel manda SIGINT ao
    ffmpeg, que fecha o arquivo. Sem isso o ffmpeg ficava órfão gravando para sempre. Só chama prctl (sem alocações)."""
    if _prctl is not None:
        _prctl(_PR_SET_PDEATHSIG, signal.SIGINT, 0, 0, 0)
    if os.getppid() != parent_pid:                     # o app já tinha morrido antes do prctl
        os._exit(0)


class Recorder:
    """Grava uma região da tela com ffmpeg (x11grab) + áudio PulseAudio/PipeWire.

    Microfone e áudio do sistema podem ser ligados e desligados durante a gravação (`set_audio`). O ffmpeg mantém
    uma entrada por fonte com um filtro `volume`, comandado pela entrada padrão. Microfone desligado não é aberto:
    a entrada dele fica no monitor do sistema, com volume zero, até ser movida para o microfone.

    Pausar fecha o trecho atual (se ficou tocável) e continuar abre outro. Ao parar, os trechos são unidos
    (concat, sem recodificar). Nada falha em silêncio: `stop()` devolve False e `failure` traz o motivo;
    `abort()` trata a queda do ffmpeg e devolve os trechos íntegros que sobraram."""

    def __init__(self, rect, mic, system_audio, out_path, exclude_xids=(), bar_xid=0, bar_rect=None):
        self.region = clip_region(rect, screen_size())   # None: fora da tela ou menor que 2×2 px
        self.mic = mic
        self.system_audio = system_audio
        self.path = out_path
        self.proc = None
        self.grab_proc = None
        self.log = None
        self.current = None         # arquivo do trecho em gravação
        self.parts = []             # trechos já fechados e tocáveis
        self.paused = False
        self.failure = ""           # motivo da última falha
        self._sources = (None, None)
        self._audio_ready = False
        self._slots = ()           # entradas de áudio do ffmpeg em execução: "mic" e/ou "sys"
        self._had_audio = False    # alguma fonte esteve ligada? senão a faixa muda é removida ao final
        self._has_track = False
        self.bar_xid = bar_xid or 0
        self.bar_rect = bar_rect
        self.exclude_xids = tuple(x for x in exclude_xids if x)

    def set_excluded_windows(self, bar_xid, bar_rect=None, exclude_xids=()):
        """Define a barra de gravação e janelas auxiliares que devem ficar fora do vídeo capturado."""
        self.bar_xid = bar_xid or 0
        self.bar_rect = bar_rect
        self.exclude_xids = tuple(x for x in exclude_xids if x)

    def _use_clean_grab(self):
        if not self.bar_xid or not x11_grab.can_exclude_windows():
            return False
        if self.bar_rect is not None and not x11_grab.rects_overlap(self.region, self.bar_rect, x11_grab.SHADOW_PAD):
            return False
        return True

    def _segment_path(self, n):
        root, ext = os.path.splitext(self.path)
        return f"{root}.parte{n}{ext}"

    def prepare_audio(self):
        """Descobre as fontes de áudio (uma vez), antes de iniciar."""
        if self._audio_ready:
            return
        self._audio_ready = True
        ffmpeg = ffmpeg_path()
        if ffmpeg and _ffmpeg_has_input(ffmpeg, "pulse"):
            self._sources = pulse_sources()

    def can_toggle(self, kind):
        """True se a fonte ("mic" ou "sys") pode ser ligada/desligada durante esta gravação."""
        mic_src, mon_src = self._sources
        return bool(mon_src) if kind == "sys" else bool(mic_src and mon_src)

    def audio_on(self, kind):
        return bool(self.system_audio if kind == "sys" else self.mic)

    def _gain(self, kind):
        """Mesmos níveis de sempre: uma fonte sozinha em 100 %, as duas juntas em 50 % cada."""
        if not self.audio_on(kind):
            return 0
        other = "mic" if kind == "sys" else "sys"
        return 0.5 if other in self._slots and self.audio_on(other) else 1

    def set_audio(self, kind, on):
        """Liga/desliga uma fonte. True se a mudança valeu (gravando ou pausado)."""
        if not self.can_toggle(kind):
            return False
        on = bool(on)
        if on == self.audio_on(kind):
            return True
        attr = "system_audio" if kind == "sys" else "mic"
        if self.paused or not self.alive():                # vale para o próximo trecho
            setattr(self, attr, on)
            return True
        if kind not in self._slots or self.proc.stdin is None:
            return False
        stream = None
        if kind == "mic":
            stream = _source_output(self.proc.pid, _stream_name("mic"))
            if stream is None:
                return False
            if on:
                if not _move_source_output(stream, self._sources[0]):
                    return False
                time.sleep(0.1)                            # o que sobrou do monitor no buffer sai ainda mudo
        setattr(self, attr, on)
        sent = self._send_gains()
        if not sent:
            setattr(self, attr, not on)
        elif on:
            self._had_audio = True
        if kind == "mic" and (not on or not sent):         # primeiro emudece, depois solta o microfone
            if sent:
                time.sleep(0.15)
            _move_source_output(stream, self._sources[1])
        return sent

    def _send_gains(self):
        try:
            for kind in self._slots:
                self.proc.stdin.write(f"cvolume@{kind} -1 volume {self._gain(kind)}\n".encode())
            self.proc.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def _audio_inputs(self):
        """[(tipo, fonte)] das entradas do ffmpeg. Desligado e controlável: entra mudo, sem abrir o microfone."""
        mic_src, mon_src = self._sources
        out = []
        if mic_src and (self.mic or mon_src):
            out.append(("mic", mic_src if self.mic else mon_src))
        if mon_src:
            out.append(("sys", mon_src))
        return out

    def start(self):
        if self.region is None:
            raise ValueError("A área selecionada é pequena demais para gravar (mínimo de 2 × 2 px dentro da tela).")
        self.prepare_audio()
        self._spawn(self.path)

    def _spawn(self, out_path):
        ffmpeg = ffmpeg_path()
        if ffmpeg is None:
            raise RuntimeError("FFmpeg não encontrado")
        x, y, w, h = self.region
        clean = self._use_clean_grab()
        self.grab_proc = None
        r_fd = w_fd = None
        audio = self._audio_inputs()
        self._slots = tuple(kind for kind, _src in audio)
        # formato já conhecido: sem a sondagem, o vídeo não perde ~0,6 s no início quando há entradas de áudio
        fast = ["-probesize", "32", "-analyzeduration", "0"] if audio else []
        if clean:
            r_fd, w_fd = os.pipe()
            os.set_inheritable(r_fd, True)
            # com "pipe:N" o ffmpeg ignora os comandos da entrada padrão, usados para ligar/desligar o áudio
            video_in = f"/proc/self/fd/{r_fd}" if audio else f"pipe:{r_fd}"
            cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", *fast,
                   "-f", "rawvideo", "-pixel_format", "bgr0", "-video_size", f"{w}x{h}", "-framerate", "30",
                   "-i", video_in]
        else:
            display = os.environ.get("DISPLAY", ":0")
            cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", *fast, "-f", "x11grab", "-framerate", "30",
                   "-draw_mouse", "1", "-video_size", f"{w}x{h}", "-i", f"{display}+{x},{y}"]
        if audio:
            for kind, source in audio:
                cmd += ["-f", "pulse", "-name", AUDIO_APP, "-stream_name", _stream_name(kind), "-i", source]
            chains = [f"[{i}:a]volume@{kind}={self._gain(kind)}[{kind if len(audio) > 1 else 'a'}]"
                      for i, (kind, _src) in enumerate(audio, 1)]
            if len(audio) > 1:
                chains.append("[mic][sys]amix=inputs=2:duration=longest:normalize=0[a]")
            cmd += ["-filter_complex", ";".join(chains), "-map", "0:v", "-map", "[a]"]
            self._has_track = True
            if any(self.audio_on(kind) for kind in self._slots):
                self._had_audio = True
        cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-pix_fmt", "yuv420p"]
        if audio:
            cmd += ["-c:a", "aac", "-b:a", "160k"]
        try:
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            cmd.append(out_path)
            if self.log is not None:                           # pausa/retomada: o log do segmento anterior não é mais necessário
                self.log.close()
            self.log = tempfile.TemporaryFile()
            self.current = out_path
            if clean:
                ex_arg = ",".join(str(i) for i in self.exclude_xids)
                grab_cmd = [sys.executable, x11_grab.__file__, str(x), str(y), str(w), str(h), "30", str(self.bar_xid), ex_arg]
                self.grab_proc = subprocess.Popen(grab_cmd, stdin=subprocess.DEVNULL, stdout=w_fd, stderr=self.log,
                                                  preexec_fn=functools.partial(_ffmpeg_preexec, os.getpid()))
                os.close(w_fd)
                w_fd = None
                self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE if audio else subprocess.DEVNULL,
                                             stdout=self.log, stderr=self.log, pass_fds=(r_fd,), preexec_fn=functools.partial(_ffmpeg_preexec, os.getpid()))
            else:
                self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=self.log, stderr=self.log,
                                             preexec_fn=functools.partial(_ffmpeg_preexec, os.getpid()))
        except Exception:
            if self.grab_proc is not None:
                try:
                    self.grab_proc.kill()
                    self.grab_proc.wait(timeout=3)
                except Exception:
                    pass
                self.grab_proc = None
            raise
        finally:
            for fd in (w_fd, r_fd):
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

    def alive(self):
        return (self.proc is not None and self.proc.poll() is None
                and (self.grab_proc is None or self.grab_proc.poll() is None))

    def _halt(self):
        """Pede ao ffmpeg que feche o arquivo ('q' ou SIGINT); por fim, kill. Devolve o código de saída."""
        p = self.proc
        if p is not None:
            try:
                if p.poll() is None:
                    if p.stdin is not None:
                        p.stdin.write(b"q")
                        p.stdin.flush()
                        p.wait(timeout=8)
                    else:
                        p.send_signal(signal.SIGINT)
                        p.wait(timeout=5)
            except Exception:                                   # pipe quebrado ou ffmpeg lento demais
                try:
                    if p.poll() is None:
                        p.send_signal(signal.SIGINT)
                        p.wait(timeout=5)
                except Exception:
                    try:
                        p.kill()
                        p.wait(timeout=5)                       # sem wait o kill deixava um zumbi
                    except Exception:
                        pass
            finally:
                try:
                    if p.stdin is not None:                     # o pipe de comandos (stdin) vazava um descritor por segmento
                        p.stdin.close()
                except Exception:
                    pass
        gp = self.grab_proc
        if gp is not None:
            try:
                if gp.poll() is None:
                    gp.terminate()
                    gp.wait(timeout=3)
            except Exception:
                try:
                    if gp.poll() is None:
                        gp.kill()
                        gp.wait(timeout=3)
                except Exception:
                    pass
            self.grab_proc = None
        return p.returncode if p is not None else None

    def pause(self):
        if self.paused or not self.alive():
            return False
        self._halt()
        self._close_segment()
        self.paused = True
        return True

    def resume(self):
        if not self.paused:
            return False
        self._spawn(self.path)                             # se falhar, o gravador continua pausado e a exceção sobe
        self.paused = False
        return True

    def _close_segment(self):
        """Fecha o trecho atual: se estiver tocável vira parte; senão (vazio/interrompido) é descartado."""
        src = self.current
        if not src or not os.path.exists(src):
            return False
        if playable(src):
            dst = self._segment_path(len(self.parts))
            os.replace(src, dst)
            self.parts.append(dst)
            return True
        _rm(src)
        return False

    def _crash_text(self):
        return self.error_text()[-600:] or "O FFmpeg encerrou inesperadamente."

    def _fail(self, text):
        self.failure = text
        if self.current and os.path.exists(self.current) and self.current not in self.parts:
            _rm(self.current)                              # trecho quebrado nunca fica na pasta do usuário
        return False

    def stop(self):
        """Para e fecha o arquivo. True se o resultado final é tocável; False = falha (motivo em `failure`)."""
        ok = self._finish()
        if ok and self._has_track and not self._had_audio:
            self._strip_audio()
        return ok

    def _strip_audio(self):
        """Nenhuma fonte foi ligada: remove a faixa muda, sem recodificar. Se falhar, o arquivo fica como está."""
        root, ext = os.path.splitext(self.path)
        tmp = f"{root}.semaudio{ext}"
        try:
            r = subprocess.run([ffmpeg_path(), "-y", "-hide_banner", "-loglevel", "error", "-i", self.path,
                                "-map", "0:v", "-c", "copy", tmp], capture_output=True, timeout=120)
            if r.returncode == 0 and playable(tmp):
                os.replace(tmp, self.path)
        except (OSError, subprocess.SubprocessError):
            pass
        finally:
            _rm(tmp)

    def _finish(self):
        if self.paused:
            return self._merge()
        if self.current is None:                           # nunca foi iniciado
            self.failure = "A gravação não começou."
            return False
        died = ((self.proc is not None and self.proc.poll() not in (None, 0))
                or (self.grab_proc is not None and self.grab_proc.poll() not in (None, 0)))   # morreu sozinho (kill, erro de áudio/tela)
        self._halt()
        if died:
            return self._fail(self._crash_text())
        if self.parts:
            self._close_segment()                          # trecho final vazio é descartado; os anteriores estão íntegros
            return self._merge()
        if playable(self.path):
            return True
        err = self.error_text()
        if "received no packets" in err:               # ffmpeg ainda não tinha quadros: parada muito cedo
            return self._fail("A gravação foi curta demais: o FFmpeg ainda não tinha quadros para gravar.")
        return self._fail(err[-600:] or "O FFmpeg não gravou nenhum quadro.")

    def _merge(self):
        """Une os trechos em `path`. Em falha o arquivo final é removido e os trechos ficam em disco (`parts`)."""
        parts = [p for p in self.parts if os.path.exists(p)]
        self.parts = parts
        if not parts:
            self.failure = self.failure or "Nenhum trecho foi gravado."
            return False
        if len(parts) == 1:
            os.replace(parts[0], self.path)
        else:
            err = self._concat(parts)
            if err or not playable(self.path):
                _rm(self.path)
                self.failure = err or "Não foi possível unir os trechos da gravação."
                return False
        for p in parts:
            _rm(p)
        self.parts = []
        return True

    def _concat(self, parts):
        """Une os trechos sem recodificar. Devolve '' se deu certo; senão, o erro do ffmpeg."""
        fd, listing = tempfile.mkstemp(suffix=".txt")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                for p in parts:
                    f.write("file '" + p.replace("'", "'\\''") + "'\n")
            r = subprocess.run([ffmpeg_path(), "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0",
                                "-i", listing, "-c", "copy", self.path], capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.SubprocessError) as e:
            return str(e)
        finally:
            _rm(listing)
        if r.returncode == 0:
            return ""
        return r.stderr.strip()[-600:] or i18n.trf("ffmpeg saiu com código {codigo}", codigo=r.returncode)

    def discard(self):
        """Para e apaga tudo o que esta gravação produziu (trechos e arquivo final)."""
        self._halt()
        for p in [self.current, self.path, *self.parts]:
            if p:
                _rm(p)
        self.parts = []

    def abort(self):
        """ffmpeg caiu durante a gravação: fecha/descarta o trecho quebrado e devolve os trechos íntegros."""
        self._halt()
        self._close_segment()
        return list(self.parts)

    def close(self):
        """Libera o log temporário do FFmpeg (chamar depois de ler `error_text`)."""
        if self.log is not None:
            try:
                self.log.close()
            except Exception:
                pass

    def error_text(self):
        if self.log is None:
            return ""
        try:
            self.log.seek(0)
            text = self.log.read().decode("utf-8", "replace")
            # respostas do ffmpeg aos comandos de volume não são erros
            return "\n".join(line for line in text.splitlines()
                             if line and not line.startswith(("Enter command:", "Command reply for "))).strip()
        except Exception:
            return ""
