"""Vigia dos atalhos de captura para quando há um menu aberto em outro programa.

Um menu aberto costuma prender o teclado, e o atalho global do Cinnamon não dispara. Os eventos brutos do
XInput 2 chegam mesmo assim: se a tecla pressionada é um atalho da Ferramenta de Captura e há um menu aberto,
este processo executa o comando do atalho (se o Cinnamon também disparar, o app ignora o segundo). Sem menu
aberto não faz nada.

Os atalhos vêm das configurações do Cinnamon, então valem as teclas que o usuário escolheu. Não registra,
guarda nem repassa nenhuma tecla."""
import ctypes
import fcntl
import os
import shlex
import subprocess
import sys

from gi.repository import Gio, GLib

if __package__:
    from . import x11_menu
else:                                                  # executado como script: sem o pacote, que carrega o GTK
    import x11_menu

SCHEMA = "org.cinnamon.desktop.keybindings"
CUSTOM_SCHEMA = "org.cinnamon.desktop.keybindings.custom-keybinding"
CUSTOM_PATH = "/org/cinnamon/desktop/keybindings/custom-keybindings/%s/"
AUTOSTART = "captura-hotkey.desktop"

SHIFT, CONTROL, ALT, SUPER = 1, 4, 8, 64
MODIFIERS = {"shift": SHIFT, "control": CONTROL, "ctrl": CONTROL, "primary": CONTROL, "alt": ALT, "mod1": ALT,
             "super": SUPER, "mod4": SUPER}
MASK = SHIFT | CONTROL | ALT | SUPER

_GENERIC_EVENT = 35
_XI_RAW_KEY_PRESS = 13
_XI_ALL_MASTER_DEVICES = 1


def parse_binding(text):
    """'<Super><Shift>s' -> (máscara, 's'); None se vazio ou com modificador desconhecido."""
    mods = 0
    while text.startswith("<"):
        name, sep, text = text[1:].partition(">")
        if not sep or name.lower() not in MODIFIERS:
            return None
        mods |= MODIFIERS[name.lower()]
    return (mods, text) if text else None


def is_capture_command(command):
    try:
        argv = shlex.split(command)
    except ValueError:
        return False
    return bool(argv) and os.path.basename(argv[0]) == "captura"


def cinnamon_bindings():
    """[(atalho, comando)] dos atalhos personalizados do Cinnamon que abrem a Ferramenta de Captura."""
    source = Gio.SettingsSchemaSource.get_default()
    if source is None or not source.lookup(SCHEMA, True) or not source.lookup(CUSTOM_SCHEMA, True):
        return []
    out = []
    for kid in Gio.Settings.new(SCHEMA).get_strv("custom-list"):
        custom = Gio.Settings.new_with_path(CUSTOM_SCHEMA, CUSTOM_PATH % kid)
        command = custom.get_string("command")
        if is_capture_command(command):
            out += [(binding, command) for binding in custom.get_strv("binding")]
    return out


class _Cookie(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong), ("send_event", ctypes.c_int),
                ("display", ctypes.c_void_p), ("extension", ctypes.c_int), ("evtype", ctypes.c_int),
                ("cookie", ctypes.c_uint), ("data", ctypes.c_void_p)]


class _Event(ctypes.Union):
    _fields_ = [("type", ctypes.c_int), ("cookie", _Cookie), ("pad", ctypes.c_long * 24)]


class _RawEvent(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong), ("send_event", ctypes.c_int),
                ("display", ctypes.c_void_p), ("extension", ctypes.c_int), ("evtype", ctypes.c_int),
                ("time", ctypes.c_ulong), ("deviceid", ctypes.c_int), ("sourceid", ctypes.c_int),
                ("detail", ctypes.c_int)]


class _EventMask(ctypes.Structure):
    _fields_ = [("deviceid", ctypes.c_int), ("mask_len", ctypes.c_int), ("mask", ctypes.POINTER(ctypes.c_ubyte))]


class Watcher:
    def __init__(self, bindings=cinnamon_bindings, run=None):
        self.read_bindings = bindings
        self.run = run or self._spawn
        self.x = x11_menu.x11()
        self.xi = x11_menu.load("Xi")
        d, window = ctypes.c_void_p, x11_menu.Window
        for lib, fn, res, args in (
                (self.x, "XConnectionNumber", ctypes.c_int, [d]), (self.x, "XPending", ctypes.c_int, [d]),
                (self.x, "XNextEvent", ctypes.c_int, [d, ctypes.POINTER(_Event)]),
                (self.x, "XGetEventData", ctypes.c_int, [d, ctypes.POINTER(_Cookie)]),
                (self.x, "XFreeEventData", None, [d, ctypes.POINTER(_Cookie)]),
                (self.x, "XQueryExtension", ctypes.c_int, [d, ctypes.c_char_p] + [ctypes.POINTER(ctypes.c_int)] * 3),
                (self.x, "XKeysymToKeycode", ctypes.c_ubyte, [d, ctypes.c_ulong]),
                (self.x, "XStringToKeysym", ctypes.c_ulong, [ctypes.c_char_p]),
                (self.x, "XQueryPointer", ctypes.c_int,
                 [d, window, ctypes.POINTER(window), ctypes.POINTER(window)] + [ctypes.POINTER(ctypes.c_int)] * 4
                 + [ctypes.POINTER(ctypes.c_uint)]),
                (self.xi, "XIQueryVersion", ctypes.c_int, [d, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]),
                (self.xi, "XISelectEvents", ctypes.c_int, [d, window, ctypes.POINTER(_EventMask), ctypes.c_int])):
            f = getattr(lib, fn)
            f.restype, f.argtypes = res, args
        self.display = self.x.XOpenDisplay(None)
        if not self.display:
            raise OSError("sem servidor X")
        opcode, event, error = ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
        major, minor = ctypes.c_int(2), ctypes.c_int(2)
        if not self.x.XQueryExtension(self.display, b"XInputExtension", ctypes.byref(opcode), ctypes.byref(event),
                                      ctypes.byref(error)) \
                or self.xi.XIQueryVersion(self.display, ctypes.byref(major), ctypes.byref(minor)):
            raise OSError("XInput 2 indisponível")
        self.opcode = opcode.value
        self.root = self.x.XDefaultRootWindow(self.display)
        bits = (ctypes.c_ubyte * 4)()
        bits[_XI_RAW_KEY_PRESS >> 3] |= 1 << (_XI_RAW_KEY_PRESS & 7)
        mask = _EventMask(_XI_ALL_MASTER_DEVICES, len(bits), bits)
        self.xi.XISelectEvents(self.display, self.root, ctypes.byref(mask), 1)
        self.x.XFlush(self.display)
        self.keys = {}
        self.reload()

    def fileno(self):
        return self.x.XConnectionNumber(self.display)

    def reload(self):
        """Traduz os atalhos para códigos de tecla uma vez, para não consultar o mapa do teclado a cada tecla."""
        keys = {}
        for binding, command in self.read_bindings():
            parsed = parse_binding(binding)
            if parsed:
                keysym = self.x.XStringToKeysym(parsed[1].encode())
                keycode = self.x.XKeysymToKeycode(self.display, keysym) if keysym else 0
                if keycode:
                    keys[(parsed[0], keycode)] = command
        self.keys = keys
        self.keycodes = {keycode for _mods, keycode in keys}

    def _modifiers(self):
        window = x11_menu.Window
        root, child, mask = window(), window(), ctypes.c_uint()
        xy = [ctypes.c_int() for _ in range(4)]
        self.x.XQueryPointer(self.display, self.root, ctypes.byref(root), ctypes.byref(child),
                             *[ctypes.byref(v) for v in xy], ctypes.byref(mask))
        return mask.value & MASK

    def dispatch(self):
        """Trata os eventos pendentes."""
        event = _Event()
        while self.x.XPending(self.display):
            self.x.XNextEvent(self.display, ctypes.byref(event))
            cookie = event.cookie
            if event.type != _GENERIC_EVENT or cookie.extension != self.opcode or cookie.evtype != _XI_RAW_KEY_PRESS:
                continue
            if not self.x.XGetEventData(self.display, ctypes.byref(cookie)):
                continue
            try:
                keycode = ctypes.cast(cookie.data, ctypes.POINTER(_RawEvent)).contents.detail
            finally:
                self.x.XFreeEventData(self.display, ctypes.byref(cookie))
            if keycode in self.keycodes:
                self.trigger(keycode)

    def trigger(self, keycode):
        """Tecla de um atalho: com menu aberto, executa o comando."""
        command = self.keys.get((self._modifiers(), keycode))
        if command and x11_menu.menu_open(self.x, self.display):
            self.run(command)

    @staticmethod
    def _spawn(command):
        try:
            child = subprocess.Popen(shlex.split(command), stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as e:
            print("captura-hotkey:", e, file=sys.stderr)
            return
        GLib.child_watch_add(GLib.PRIORITY_DEFAULT, child.pid, lambda *_: child.poll())


def _single_instance():
    """Trava por display; None se já há um vigia."""
    name = "captura-hotkey-" + os.environ.get("DISPLAY", "").replace("/", "_") + ".lock"
    handle = open(os.path.join(GLib.get_user_runtime_dir(), name), "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def ensure_running():
    """Chamado pelo app: inicia o vigia agora e a cada login. Respeita o autostart desativado pelo usuário."""
    if os.environ.get("CAPTURA_NO_HOTKEY") or not cinnamon_bindings():
        return False
    user = os.path.join(GLib.get_user_config_dir(), "autostart", AUTOSTART)
    system = os.path.join("/etc/xdg/autostart", AUTOSTART)
    script = os.path.abspath(__file__)
    try:
        with open(user, encoding="utf-8") as f:
            entry = f.read()
    except OSError:
        entry = ""
    if "Hidden=true" in entry or "X-GNOME-Autostart-enabled=false" in entry:
        return False
    if not entry and not os.path.exists(system):
        os.makedirs(os.path.dirname(user), exist_ok=True)
        with open(user, "w", encoding="utf-8") as f:
            f.write("[Desktop Entry]\nType=Application\nName=Snipping Tool: shortcut with open menus\n"
                    "Name[pt_BR]=Ferramenta de Captura: atalho com menus abertos\n"
                    f'Exec={sys.executable} -s "{script}"\nNoDisplay=false\nTerminal=false\n'
                    "OnlyShowIn=X-Cinnamon;\n")
    # -s: sem os pacotes do usuário, que podem carregar bibliotecas pesadas (CUDA) em todo processo Python
    subprocess.Popen([sys.executable, "-s", script], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    return True


def main():
    lock = _single_instance()
    if lock is None:
        return 0
    watcher = Watcher()
    loop = GLib.MainLoop()

    def readable(*_):
        watcher.dispatch()
        return True
    GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, watcher.fileno(), GLib.IOCondition.IN, readable)
    settings = []
    source = Gio.SettingsSchemaSource.get_default()
    if source is not None and source.lookup(SCHEMA, True):
        # mudou a lista ou um atalho: relê tudo
        base = Gio.Settings.new(SCHEMA)
        settings.append(base)

        def rebind(*_):
            del settings[1:]
            for kid in base.get_strv("custom-list"):
                custom = Gio.Settings.new_with_path(CUSTOM_SCHEMA, CUSTOM_PATH % kid)
                custom.connect("changed", lambda *_a: watcher.reload())
                custom.get_strv("binding")             # o dconf só avisa depois da primeira leitura
                settings.append(custom)
            watcher.reload()
        base.connect("changed::custom-list", rebind)
        rebind()
    loop.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
