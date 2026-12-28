"""Aplicação: instância única (D-Bus), fluxos de captura, gravação, OCR, cor, notificações."""
import os
import shutil
import subprocess
import sys
import threading
import time

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
import cairo
from gi.repository import Gtk, Gdk, Gio, GLib

from . import APP_ID, grab, hotkey, i18n, icons, keybindings, services, theme, x11_grab
from .config import settings
from .overlay import Overlay
from .window import EditorWindow


class CountdownWindow(Gtk.Window):
    """Contagem regressiva exibida no topo da tela antes de uma captura com atraso."""

    def __init__(self, seconds, on_done):
        super().__init__(type=Gtk.WindowType.POPUP)
        self.left = seconds
        self.on_done = on_done
        self.set_app_paintable(True)
        self.set_visual(self.get_screen().get_rgba_visual())
        self.set_keep_above(True)
        self.set_default_size(220, 84)
        self.da = Gtk.DrawingArea()
        self.da.connect("draw", self.draw)
        self.add(self.da)
        x, y, w, h = grab.monitor_at(*grab.pointer_position())
        self.move(x + (w - 220) // 2, y + 24)
        self.show_all()
        GLib.timeout_add(1000, self.tick)

    def draw(self, w, cr):
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        pal = theme.palette()
        r = 12
        cr.new_sub_path()
        W, H = 220, 84
        cr.arc(W - r, r, r, -1.5708, 0); cr.arc(W - r, H - r, r, 0, 1.5708)
        cr.arc(r, H - r, r, 1.5708, 3.1416); cr.arc(r, r, r, 3.1416, 4.7124); cr.close_path()
        cr.set_source_rgba(*annot_rgb(pal["card"]), 0.97)
        cr.fill_preserve()
        cr.set_source_rgba(*annot_rgb(pal["border2"]), 1)
        cr.set_line_width(1)
        cr.stroke()
        cr.set_source_rgb(*annot_rgb(pal["text"]))
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(30)
        t = str(self.left)
        e = cr.text_extents(t)
        cr.move_to(W / 2 - e.width / 2 - e.x_bearing, 40)
        cr.show_text(t)
        cr.set_font_size(11)
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        t = "Capturando em instantes…"
        e = cr.text_extents(t)
        cr.move_to(W / 2 - e.width / 2 - e.x_bearing, 66)
        cr.show_text(t)

    def tick(self):
        self.left -= 1
        if self.left <= 0:
            self.destroy()
            GLib.timeout_add(120, lambda: (self.on_done(), False)[1])
            return False
        self.da.queue_draw()
        return True


def annot_rgb(h):
    h = h.lstrip("#")
    return int(h[0:2], 16) / 255, int(h[2:4], 16) / 255, int(h[4:6], 16) / 255


class RecordingBar(Gtk.Window):
    """Barra de gravação (medida no Windows 11): [pausar] [parar] 00:00:00 [mic] [áudio] | [descartar]; 258x48."""
    W, H = 258, 48
    BOXES = dict(pause=(4, 8, 32, 32), stop=(44, 8, 32, 32), mic=(148, 8, 32, 32), audio=(180, 8, 32, 32), trash=(221, 8, 32, 32))

    AUDIO_ICONS = dict(mic=("mic_off", "mic_on"), sys=("screen_audio_off", "screen_audio"))

    def __init__(self, on_stop, on_discard, rect, on_pause=None, audio=None, on_audio=None):
        """`audio`: {"mic"|"sys": (pode alternar, ligado)}; sem ele, o estado das preferências, sem clique."""
        super().__init__(type=Gtk.WindowType.POPUP)
        self.elapsed = 0.0
        self.t_run = time.time()
        self.paused = False
        self.on_pause = on_pause
        self.set_app_paintable(True)
        vis = self.get_screen().get_rgba_visual()
        if vis is not None:
            self.set_visual(vis)
        self.set_accept_focus(False)
        self.set_keep_above(True)
        self.get_style_context().add_class("cap-window")
        frame = Gtk.EventBox()
        frame.set_visible_window(True)
        frame.get_style_context().add_class("ov-bar")
        frame.set_size_request(self.W, self.H)
        fx = Gtk.Fixed()
        frame.add(fx)
        self.add(frame)
        col = theme.icon_color()
        self.col = col

        def mk(name, icon, tip, cb, css=()):
            x, y, w, h = self.BOXES[name]
            btn = Gtk.Button()
            ctx = btn.get_style_context()
            ctx.add_class("ov-btn")
            for c in css:
                ctx.add_class(c)
            btn.set_size_request(w, h)
            btn.set_can_focus(False)
            btn.add(icons.image(icon, 20, "#b4b4b4" if icon.endswith("_off") and name == "mic" else col))
            btn.set_tooltip_text(tip)
            btn.get_accessible().set_name(tip)
            btn.connect("clicked", lambda *_: cb())
            fx.put(btn, x, y)
            return btn
        self.btn_pause = mk("pause", "pause", "Pausar", self.toggle_pause)
        self.btn_stop = mk("stop", "rec_stop", "Parar gravação", on_stop)
        self.lbl = Gtk.Label(label="00:00:00")
        self.lbl.get_style_context().add_class("ov-time")
        self.lbl.get_style_context().add_class("rec")
        fx.put(self.lbl, 85, 14)
        if audio is None:
            audio = dict(mic=(False, settings["rec_mic"]), sys=(False, settings["rec_system_audio"]))
        self.audio_on = {}
        for kind, box, tip, unavailable in (("mic", "mic", "Microfone", "Nenhum microfone disponível"),
                                            ("sys", "audio", "Áudio do computador", "Áudio do computador indisponível")):
            enabled, on = audio[kind]
            self.audio_on[kind] = bool(on)
            icon = self.AUDIO_ICONS[kind][bool(on)]
            btn = mk(box, icon, tip if enabled else unavailable, lambda k=kind: self.toggle_audio(k, on_audio))
            btn.set_sensitive(bool(enabled))
            setattr(self, "btn_" + box, btn)
        sep = Gtk.Box()
        sep.get_style_context().add_class("ov-sep")
        sep.set_size_request(1, 24)
        fx.put(sep, 217, 12)
        self.btn_trash = mk("trash", "trash", "Descartar", on_discard)
        self.show_all()
        x, y, w, h = rect
        mx, my, mw, mh = grab.monitor_at(x + w // 2, y + h // 2)
        bx, by = self._bar_position(rect, (mx, my, mw, mh))
        self.move(bx, by)
        self.timer = GLib.timeout_add(250, self.tick)

    @classmethod
    def _bar_position(cls, rect, mon):
        """Posição padrão (topo do monitor); sem compositor X11, move para fora da área gravada se houver espaço."""
        mx, my, mw, mh = mon
        dx, dy = mx + (mw - cls.W) // 2, my + 13
        if x11_grab.can_exclude_windows() or not x11_grab.rects_overlap((dx, dy, cls.W, cls.H), rect, pad=2):
            return dx, dy
        rx, ry, rw, rh = rect
        gap = 8
        cx = max(mx + 8, min(mx + mw - cls.W - 8, rx + (rw - cls.W) // 2))
        cy = max(my + 8, min(my + mh - cls.H - 8, ry + (rh - cls.H) // 2))
        candidates = [
            (cx, ry - cls.H - gap),
            (cx, ry + rh + gap),
            (rx - cls.W - gap, cy),
            (rx + rw + gap, cy),
        ]
        for px, py in candidates:
            if mx <= px and px + cls.W <= mx + mw and my <= py and py + cls.H <= my + mh:
                return px, py
        for omx, omy, omw, omh in grab.monitors():
            if (omx, omy, omw, omh) != mon:
                ox, oy = omx + (omw - cls.W) // 2, omy + 13
                if not x11_grab.rects_overlap((ox, oy, cls.W, cls.H), rect, pad=2):
                    return ox, oy
        return dx, dy

    def seconds(self):
        return int(self.elapsed + (0 if self.paused else time.time() - self.t_run))

    def toggle_audio(self, kind, on_audio):
        on = not self.audio_on[kind]
        if on_audio is None or not on_audio(kind, on):
            return
        self.audio_on[kind] = on
        icon = self.AUDIO_ICONS[kind][on]
        btn = self.btn_mic if kind == "mic" else self.btn_audio
        btn.get_child().set_from_pixbuf(icons.pixbuf(icon, 20, "#b4b4b4" if icon == "mic_off" else self.col))

    def toggle_pause(self):
        if self.on_pause is not None and not self.on_pause(not self.paused):
            return
        if self.paused:
            self.paused = False
            self.t_run = time.time()
        else:
            self.elapsed += time.time() - self.t_run
            self.paused = True
        icon = "play" if self.paused else "pause"
        self.btn_pause.get_child().set_from_pixbuf(icons.pixbuf(icon, 20, self.col))
        self.btn_pause.set_tooltip_text("Continuar" if self.paused else "Pausar")
        self.tick()

    def tick(self):
        s = self.seconds()
        self.lbl.set_text(f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}")
        return True

    def close_bar(self):
        GLib.source_remove(self.timer)
        self.destroy()


class OutlineWindow(Gtk.Window):
    """Moldura pontilhada rosa de 2 px ao redor da região gravada, fora da área capturada (medido no Windows 11)."""
    PAD = 2

    def __init__(self, rect):
        super().__init__(type=Gtk.WindowType.POPUP)
        x, y, w, h = rect
        p = self.PAD
        self.set_app_paintable(True)
        self.set_visual(self.get_screen().get_rgba_visual())
        self.set_keep_above(True)
        self.set_accept_focus(False)
        self.set_default_size(w + 2 * p, h + 2 * p)
        self.W, self.H = w + 2 * p, h + 2 * p
        self.connect("draw", self.draw)
        self.move(x - p, y - p)
        self.show_all()
        reg = cairo.Region()
        self.input_shape_combine_region(reg)
        # formato real da janela: sem compositor o interior transparente viraria um retângulo preto sobre a gravação
        shape = cairo.Region()
        for x, y, w_, h_ in self.rects():
            shape.union(cairo.RectangleInt(x, y, w_, h_))
        self.shape_combine_region(shape)

    def rects(self):
        """Pixels ligados da moldura: 2 px ligado / 2 px desligado nas quatro bordas."""
        p, W, H = self.PAD, self.W, self.H
        out = []
        for k in range(W):
            if (k + 3) % 4 < 2 or k < p or k >= W - p:
                out.append((k, 0, 1, p))
                out.append((k, H - p, 1, p))
        for k in range(p, H - p):
            if (k + 1) % 4 < 2:
                out.append((0, k, p, 1))
                out.append((W - p, k, p, 1))
        return out

    def draw(self, w, cr):
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        cr.set_source_rgb(0.749, 0.408, 0.506)             # #bf6881
        cr.set_antialias(cairo.ANTIALIAS_NONE)
        for x, y, w_, h_ in self.rects():
            cr.rectangle(x, y, w_, h_)
        cr.fill()


class CapturaApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.windows = []
        self.overlay = None
        self.recorder = None
        self.rec_bar = None
        self.rec_outline = None
        self.rec_dest = None
        self._rec_begin_id = 0
        self._rec_check_id = 0
        self.capturing = False
        self.add_main_option("snip", ord("s"), 0, 0, i18n.tr("Abre a sobreposição de captura"), None)
        self.add_main_option("capture", ord("c"), 0, 0, i18n.tr("Abre já no modo captura (como Novo); ao terminar o programa fecha"), None)
        self.add_main_option("ocr", 0, 0, 0, i18n.tr("Extrator de texto"), None)
        self.add_main_option("color", 0, 0, 0, i18n.tr("Seletor de cores"), None)
        self.add_main_option("record", 0, 0, 0, i18n.tr("Gravação de tela"), None)
        self.add_main_option("settings", 0, 0, 0, i18n.tr("Abre as Configurações"), None)
        self.add_main_option("background", 0, 0, 0, i18n.tr("Fica residente, sem janela"), None)
        self.add_main_option("fullscreen", 0, 0, 0, i18n.tr("Abre a captura no modo Tela inteira"), None)

    # ------------------------------------------------------------ ciclo
    def do_startup(self):
        Gtk.Application.do_startup(self)
        theme.apply()
        Gtk.Settings.get_default().connect("notify::gtk-theme-name", lambda *a: self.apply_theme())
        try:
            self.exe = os.path.abspath(sys.argv[0])
            cmd = os.path.expanduser("~/.local/bin/captura") + " --snip" if os.path.exists(os.path.expanduser("~/.local/bin/captura")) else self.exe + " --snip"
            keybindings.ensure_snip_binding(cmd)
        except Exception as e:
            print("atalho global não configurado:", e)
        try:
            hotkey.ensure_running()
        except Exception as e:
            print("atalho com menus abertos indisponível:", e)

    def do_command_line(self, cl):
        opts = cl.get_options_dict().end().unpack()
        files = [f for f in cl.get_arguments()[1:] if not f.startswith("-")]
        if "background" in opts:
            self.hold()
            return 0
        if "settings" in opts:
            w = self.get_window()
            w.show_page("settings")
            w.present()
        elif "capture" in opts:
            self.start_capture("snip", settings["delay"], from_app=True)
        elif "snip" in opts:
            self.start_capture("snip", 0)
        elif "ocr" in opts:
            self.start_capture("ocr", 0)
        elif "color" in opts:
            self.start_capture("color", 0)
        elif "record" in opts:
            self.start_capture("snip", 0, mode="video")
        elif "fullscreen" in opts:
            settings["shape"] = "fullscreen"
            self.start_capture("snip", 0)
        elif files:
            w = self.get_window(new=settings["shot_multi_window"])
            w.open_file(files[0])
        else:
            self.get_window().present()
        return 0

    def get_window(self, new=False):
        self.windows = [w for w in self.windows if w.get_realized() or w.get_visible()]
        if new or not self.windows:
            w = EditorWindow(self)
            w.connect("destroy", lambda ww: self._window_gone(ww))
            self.windows.append(w)
            mx, my, mw, mh = grab.monitor_at(*grab.pointer_position())
            w.move(mx + max(0, (mw - 1000) // 2), my + max(0, (mh - 700) // 3))
            w.show()
            return w
        return self.windows[-1]

    def _window_gone(self, w):
        if w in self.windows:
            self.windows.remove(w)

    def apply_theme(self):
        theme.apply()
        for w in self.windows:
            w.retheme()
            w.queue_draw()

    # ------------------------------------------------------------ captura
    def start_capture(self, tool="snip", delay=0, from_app=False, *, mode="photo"):
        if self.capturing or self.recorder is not None:
            return
        self.capturing = True
        self.hold()
        self._held = getattr(self, "_held", 0) + 1
        self._from_app = from_app
        self._hidden = [w for w in self.windows if w.get_visible()]
        for w in self._hidden:
            w.hide()
        if delay and tool == "snip":
            GLib.timeout_add(150, lambda: (CountdownWindow(delay, lambda: self._grab_and_show(tool, mode)), False)[1])
        else:
            # dá tempo para a animação de fechar a janela terminar antes de congelar a tela
            GLib.timeout_add(480 if self._hidden else 80, lambda: (self._grab_and_show(tool, mode), False)[1])

    def _grab_and_show(self, tool, mode):
        try:
            surf = grab.grab_screen()
        except Exception as e:
            self.capturing = False
            services.notify("Ferramenta de Captura", i18n.trf("Não foi possível capturar a tela: {erro}", erro=e))
            self._restore_windows()
            self._release()
            return
        self.overlay = Overlay(surf, lambda kind, payload: self._on_overlay(kind, payload, surf), tool, mode=mode)
        self.overlay.present_grabbed()

    def _restore_rec_windows(self):
        for w in getattr(self, "_rec_hidden", []):
            w.show()
        self._rec_hidden = []

    def _restore_windows(self):
        for w in self._hidden:
            w.show()
        self._hidden = []

    def _release(self, delay_ms=0):
        """Libera o hold da captura; o processo só encerra se não restar janela, gravação ou notificação."""
        if getattr(self, "_held", 0) > 0:
            self._held -= 1
            if delay_ms:
                GLib.timeout_add(delay_ms, lambda: (self.release(), False)[1])
            else:
                self.release()

    def _on_overlay(self, kind, payload, surf):
        try:
            self._on_overlay_inner(kind, payload, surf)
        finally:
            if kind == "video":
                pass                       # o hold da gravação é liberado em stop_recording/falha
            elif kind == "cancel":
                self._release()
            elif kind == "textcopy":
                self._release(3800)        # só o aviso "Texto copiado" precisa ficar vivo (~3,3 s)
            else:
                self._release(60000)       # mantém o processo vivo p/ ações das notificações

    def _on_overlay_inner(self, kind, payload, surf):
        shape = getattr(self.overlay, "shape", None)          # tela inteira, janela, retângulo ou forma livre: nomeia a captura no aviso
        self.capturing = False
        self.overlay = None
        if kind == "cancel":
            self._restore_windows()
            return
        if kind == "color":
            services.copy_text(payload)
            self._restore_windows_if_app()
            services.notify("Seletor de cores", i18n.trf("A cor {cor} foi copiada para a área de transferência.", cor=payload), "applications-graphics")
            return
        if kind == "textcopy":
            self._restore_windows_if_app()         # com janela aberta, volta para ela; sem janela, o programa fecha após o aviso
            services.copy_text(payload)
            from . import overlay_text
            overlay_text.show_toast("Texto copiado", grab.monitor_at(*grab.pointer_position()))
            return
        if kind == "ocr":
            self._restore_windows_if_app()
            self.run_ocr(payload)
            return
        if kind == "video":
            self._rec_hidden, self._hidden = list(self._hidden), []      # reaparecem quando a gravação terminar
            self.start_recording(payload)
            return
        self.handle_image(payload, shape)

    def _restore_windows_if_app(self, show=True):
        if show and self._hidden:
            self._restore_windows()
        self._hidden = []

    CAPTURED_TITLES = {"fullscreen": "Tela capturada", "all_screens": "Todas as telas capturadas",
                       "window": "Janela capturada", "rectangle": "Região capturada", "freeform": "Região capturada"}

    def handle_image(self, pb, shape=None):
        """Faz o que a opção "Após a captura" manda: notify (copia e avisa), editor, copy ou save."""
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, pb.get_width(), pb.get_height())
        cr = cairo.Context(surf)
        Gdk.cairo_set_source_pixbuf(cr, pb, 0, 0)
        cr.paint()
        border = (settings["shot_border_color"], settings["shot_border_width"]) if settings["shot_border"] else None
        out = surf
        if border:
            from . import annot
            out = annot.render(surf, [], border)
        after = settings["shot_after"]
        # "Apenas salvar" grava na pasta de capturas mesmo com o salvamento automático desligado; nas outras o interruptor manda
        path = services.autosave(out, force=(after == "save"))
        if after in ("notify", "copy"):
            services.copy_surface(out, path)           # com o arquivo salvo, a cópia também serve a quem lê arquivos primeiro
        save_failed = after == "save" and path is None
        # Só a escolha em Configurações manda (inclusive com "Novo" ou com a janela do app aberta); a marcação rápida, que o usuário
        # liga de propósito na barra de captura, e a falha ao salvar também abrem o editor
        open_editor = settings["quick_markup"] or after == "editor" or save_failed
        if not open_editor:
            self._restore_windows()                    # as janelas escondidas para capturar voltam sem virar editor
        self._hidden = []
        if save_failed:                                # sem copiar nem notificar, a captura se perderia: abre no editor para salvar à mão
            services.notify("Não foi possível salvar a captura", "A captura foi aberta no editor para que você possa salvá-la.", "dialog-error")
        if open_editor:
            w = self.get_window(new=settings["shot_multi_window"] and bool(self.windows) and self.windows[-1].canvas.base is not None)
            w.load_surface(surf, new_capture=True, path=path)
            return
        if after != "notify":
            return                                     # copy: já está na área de transferência; save: já está na pasta
        def open_it():
            w = self.get_window(new=settings["shot_multi_window"] and bool(self.windows) and self.windows[-1].canvas.base is not None)
            w.load_surface(surf, new_capture=True, path=path)
        services.notify(self.CAPTURED_TITLES.get(shape, "Captura feita"), "Copiada para a área de transferência.", path or "camera-photo",
                        [("default", "Marcar e compartilhar", open_it)])

    # ------------------------------------------------------------ OCR
    def run_ocr(self, pb, parent=None):
        if not services.ocr_available():
            self.msg(parent, "Extrator de Texto indisponível",
                     "O Extrator de Texto usa o Tesseract OCR, que não está instalado.\n\nInstale com:\n  sudo apt install tesseract-ocr tesseract-ocr-por tesseract-ocr-eng")
            return

        def work():
            try:
                text = services.ocr_pixbuf(pb)
            except Exception as e:
                text = ""
                GLib.idle_add(self.msg, parent, "Falha ao extrair o texto", str(e))
                return
            GLib.idle_add(self._ocr_done, text, parent)
        threading.Thread(target=work, daemon=True).start()

    def _ocr_done(self, text, parent):
        if not text:
            services.notify("Extrator de Texto", "Nenhum texto foi encontrado na região selecionada.")
            return False
        services.copy_text(text)
        services.notify("Extrator de Texto", i18n.tr("O texto foi copiado para a área de transferência.") + "\n" + (text[:90] + "…" if len(text) > 90 else text), "edit-copy")
        return False

    def ocr_current(self, win):
        s = win.current_surface()
        if s is not None:
            self.run_ocr(services.surface_to_pixbuf(s), win)

    def msg(self, parent, title, text):
        d = Gtk.MessageDialog(parent=parent, flags=0, message_type=Gtk.MessageType.INFO, buttons=Gtk.ButtonsType.CLOSE, text=title)
        d.format_secondary_text(text)
        d.run()
        d.destroy()
        return False

    # ------------------------------------------------------------ gravação
    def start_recording(self, rect):
        if not services.ffmpeg_path():
            self._restore_rec_windows()
            self._release()
            self.msg(None, "FFmpeg não encontrado", "A gravação de tela precisa do FFmpeg.\n\nInstale com:\n  sudo apt install ffmpeg")
            return
        d = settings.rec_directory if settings["rec_autosave"] else self._rec_scratch_dir()
        name = services.timestamp_name("Gravação de tela", "mp4")
        self.rec_dest = services.unique_path(d, name)
        scale = grab.root_scale()
        pixels = tuple(v * scale for v in rect)
        recorder = services.Recorder(pixels, settings["rec_mic"], settings["rec_system_audio"], self.rec_dest)
        if recorder.region is None:                       # fora da tela ou menor que 2×2: nem abre a barra
            self._restore_rec_windows()
            self._release()
            self.msg(None, "Área pequena demais", "Selecione uma área de pelo menos 2 × 2 pixels dentro da tela.")
            return
        self.recorder = recorder
        missing = services.missing_audio(settings["rec_mic"], settings["rec_system_audio"])
        if missing:
            services.notify("Gravação de tela", i18n.trf("Sem acesso a: {itens}. A gravação seguirá sem esse áudio.", itens=", ".join(i18n.tr(m) for m in missing)), "video-x-generic")
        region = recorder.region if scale == 1 else tuple(v // scale for v in recorder.region)
        self.rec_outline = OutlineWindow(region)
        recorder.prepare_audio()
        # sem como alternar, o ícone só mostra o que de fato será gravado
        audio = {kind: (recorder.can_toggle(kind), recorder.audio_on(kind) and label not in missing)
                 for kind, label in (("mic", "microfone"), ("sys", "áudio do sistema"))}
        self.rec_bar = RecordingBar(self.stop_recording, lambda: self.stop_recording(discard=True), region,
                                    on_pause=self._pause_rec, audio=audio, on_audio=self._set_rec_audio)
        self._rec_begin_id = GLib.timeout_add(350, self._begin_rec)

    def _excluded_bar_info(self):
        bar = self.rec_bar
        if bar is None:
            return 0, None, ()
        bar_win = bar.get_window()
        bar_xid = bar_win.get_xid() if bar_win is not None and hasattr(bar_win, "get_xid") else 0
        if not isinstance(bar_xid, int) or bar_xid <= 0:
            return 0, None, ()
        scale = grab.root_scale()
        bx, by = bar.get_position()
        bar_rect = (bx * scale, by * scale, bar.W * scale, bar.H * scale)
        xids = [bar_xid]
        out = self.rec_outline
        out_win = out.get_window() if out is not None else None
        out_xid = out_win.get_xid() if out_win is not None and hasattr(out_win, "get_xid") else 0
        if isinstance(out_xid, int) and out_xid > 0:
            xids.append(out_xid)
        return bar_xid, bar_rect, xids

    def _begin_rec(self):
        self._rec_begin_id = 0
        if self.recorder is None:
            return False
        try:
            bar_xid, bar_rect, exclude_xids = self._excluded_bar_info()
            if bar_xid:
                self.recorder.set_excluded_windows(bar_xid, bar_rect, exclude_xids)
            self.recorder.start()
        except Exception as error:
            r = self.recorder
            try:
                r.stop()
            finally:
                self._teardown_rec(release_delay=0)
                r.close()
            self.msg(None, "A gravação falhou", str(error))
            return False
        self._rec_check_id = GLib.timeout_add(1200, self._check_rec)
        return False

    def _pause_rec(self, pause):
        """Barra de gravação: pausa/continua. Devolve False se não foi possível (a barra não muda)."""
        r = self.recorder
        if r is None:
            return False
        try:
            ok = r.pause() if pause else r.resume()
        except Exception as error:
            self.msg(None, "Não foi possível pausar a gravação" if pause else "Não foi possível continuar a gravação", str(error))
            return False
        if ok and not pause and self._rec_check_id == 0:
            self._rec_check_id = GLib.timeout_add(1200, self._check_rec)
        return ok

    def _set_rec_audio(self, kind, on):
        """Barra de gravação: liga/desliga microfone ou áudio do computador. Vale só para esta gravação."""
        r = self.recorder
        if r is None:
            return False
        ok = r.set_audio(kind, on)
        if not ok:
            services.notify("Gravação de tela", i18n.tr("Não foi possível alterar o áudio da gravação."), "video-x-generic")
        return ok

    def _check_rec(self):
        self._rec_check_id = 0
        r = self.recorder
        if r is not None and not r.paused and not r.alive():
            err = r.error_text()
            kept = r.abort()                              # apaga o trecho quebrado; trechos íntegros ficam para o usuário
            self._teardown_rec()
            r.close()
            text = err[-600:] or i18n.tr("O FFmpeg encerrou inesperadamente.")
            if kept:
                text += "\n\n" + i18n.tr("Os trechos já gravados foram mantidos em:") + "\n" + "\n".join(kept)
            self.msg(None, "A gravação falhou", text)
        return False

    def _teardown_rec(self, release_delay=60000):
        """Desmonta a UI da gravação (barra, moldura, timers) e devolve as janelas escondidas. Quem chama fecha o gravador."""
        for attr in ("_rec_begin_id", "_rec_check_id"):
            source_id = getattr(self, attr, 0)
            if source_id:
                GLib.source_remove(source_id)
                setattr(self, attr, 0)
        self._release(release_delay)
        if self.rec_bar:
            self.rec_bar.close_bar()
        if self.rec_outline:
            self.rec_outline.destroy()
        self.rec_bar = self.rec_outline = None
        self._restore_rec_windows()                       # também em falha: o editor não pode ficar escondido
        self.recorder = None

    @staticmethod
    def _remove_quietly(path):
        if not path:
            return
        try:
            os.remove(path)
        except OSError:
            pass

    @staticmethod
    def _rec_scratch_dir():
        d = os.path.join(GLib.get_user_cache_dir(), "captura", "recordings")
        os.makedirs(d, exist_ok=True)
        return d

    def ask_save_recording(self, tmp_path):
        """Com o salvamento automático desligado: pergunta onde salvar. None descarta a gravação."""
        while True:
            d = Gtk.MessageDialog(message_type=Gtk.MessageType.QUESTION, text="Salvar a gravação de tela?")
            d.format_secondary_text("O salvamento automático está desativado. Se você descartar, a gravação será perdida.")
            d.add_buttons("Descartar", Gtk.ResponseType.REJECT, "Salvar", Gtk.ResponseType.YES)
            r = d.run()
            d.destroy()
            if r != Gtk.ResponseType.YES:
                return None
            fc = Gtk.FileChooserDialog(title="Salvar gravação de tela", action=Gtk.FileChooserAction.SAVE)
            fc.add_buttons("Cancelar", Gtk.ResponseType.CANCEL, "Salvar", Gtk.ResponseType.OK)
            fc.set_do_overwrite_confirmation(True)
            if os.path.isdir(settings.rec_directory):
                fc.set_current_folder(settings.rec_directory)
            fc.set_current_name(os.path.basename(tmp_path))
            ok = fc.run() == Gtk.ResponseType.OK
            path = fc.get_filename() if ok else None
            fc.destroy()
            if path:
                return path if os.path.splitext(path)[1] else path + ".mp4"

    def stop_recording(self, discard=False):
        r = self.recorder
        if r is None:
            return
        dest = self.rec_dest
        self._teardown_rec()
        result = {}

        def work():
            try:
                if discard:
                    r.discard()
                    result["ok"] = True
                else:
                    result["ok"] = r.stop() is not False
            except Exception as error:               # a thread não pode morrer calada: vira falha informada
                result["ok"], result["error"] = False, str(error)

        self._stop_job = job = threading.Thread(target=work, daemon=True)     # o ffmpeg leva um instante para fechar o arquivo
        job.start()
        self._finish_stop_pending = True

        def poll():
            if job.is_alive():
                return GLib.SOURCE_CONTINUE
            self._finish_stop_pending = False
            failure = None
            if not discard and not result.get("ok"):
                failure = self._rec_failure_text(r, result.get("error"))
            r.close()
            self._finish_recording(dest, discard, failure)
            return GLib.SOURCE_REMOVE
        GLib.timeout_add(40, poll)

    @staticmethod
    def _rec_failure_text(r, error=None):
        text = i18n.tr(r.failure) if r.failure else (error or i18n.tr("O FFmpeg não conseguiu gravar o vídeo."))
        if r.parts:
            text += "\n\n" + i18n.tr("Os trechos já gravados foram mantidos em:") + "\n" + "\n".join(r.parts)
        return text

    def wait_stop(self):
        """Usado nos testes: espera a thread de parada e a finalização."""
        job = getattr(self, "_stop_job", None)
        if job is not None:
            job.join()
        end = time.monotonic() + 3
        while getattr(self, "_finish_stop_pending", False) and time.monotonic() < end:
            GLib.MainContext.default().iteration(False)
            time.sleep(.005)

    def _finish_recording(self, dest, discard, failure=None):
        if discard:
            self._remove_quietly(dest)
            return
        if failure is not None:                           # falha já sabida: não anuncia "salva"
            self._remove_quietly(dest)
            self.msg(None, "A gravação falhou", failure)
            return
        if not os.path.exists(dest):
            return
        if not settings["rec_autosave"]:
            final = self.ask_save_recording(dest)
            if not final:
                self._remove_quietly(dest)
                return
            try:
                os.makedirs(os.path.dirname(final), exist_ok=True)
                shutil.move(dest, final)
            except OSError as e:
                self.msg(None, "Não foi possível salvar a gravação", i18n.trf("{erro}\n\nO arquivo foi mantido em:\n{caminho}", erro=e, caminho=dest))
                return
            dest = final
        self._after_recording(dest)

    def _after_recording(self, dest):
        """"Após a captura" também vale para gravações, que já estão salvas: copiar o arquivo, avisar ou abrir no reprodutor padrão
        (o app não tem editor de vídeo)."""
        after = settings["shot_after"]
        if after in ("notify", "copy"):
            try:
                services.copy_file(dest)
            except Exception as error:
                print("não foi possível copiar a gravação:", error)
        opener = lambda: subprocess.Popen(["xdg-open", dest])
        if after == "editor":
            opener()
        elif after == "notify":
            services.notify("Gravação de tela salva", os.path.basename(dest) + "\n" + i18n.tr("Selecione para abrir."), "video-x-generic",
                            [("default", "Abrir", opener)])

    def toast_in_window(self, text):
        for w in self.windows:
            if w.is_active():
                w.show_toast(text)
                return
        if self.windows:
            self.windows[-1].show_toast(text)


def main(argv=None):
    app = CapturaApp()
    return app.run(argv if argv is not None else sys.argv)
