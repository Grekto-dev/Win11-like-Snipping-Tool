"""Menus abertos de outros programas (X11, via ctypes; sem GTK, para o vigia de atalhos ficar leve).

Um menu aberto costuma prender o teclado ou o ponteiro (grab): o atalho global do gerenciador de janelas não
dispara, ou o overlay de captura não consegue receber entrada. Só contam janelas declaradas como menu, para não agir sobre
outros grabs (máquina virtual, jogo, bloqueio de tela)."""
import ctypes
import ctypes.util

MENU_TYPES = ("_NET_WM_WINDOW_TYPE_MENU", "_NET_WM_WINDOW_TYPE_POPUP_MENU",
              "_NET_WM_WINDOW_TYPE_DROPDOWN_MENU", "_NET_WM_WINDOW_TYPE_COMBO")

Window = Atom = ctypes.c_ulong
_IS_VIEWABLE = 2
_XA_ATOM = 4


class _Attributes(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int), ("width", ctypes.c_int), ("height", ctypes.c_int),
                ("border_width", ctypes.c_int), ("depth", ctypes.c_int), ("visual", ctypes.c_void_p),
                ("root", Window), ("class_", ctypes.c_int), ("bit_gravity", ctypes.c_int),
                ("win_gravity", ctypes.c_int), ("backing_store", ctypes.c_int), ("backing_planes", ctypes.c_ulong),
                ("backing_pixel", ctypes.c_ulong), ("save_under", ctypes.c_int), ("colormap", ctypes.c_ulong),
                ("map_installed", ctypes.c_int), ("map_state", ctypes.c_int), ("all_event_masks", ctypes.c_long),
                ("your_event_mask", ctypes.c_long), ("do_not_propagate_mask", ctypes.c_long),
                ("override_redirect", ctypes.c_int), ("screen", ctypes.c_void_p)]


_ERROR_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
_ignore_errors = _ERROR_HANDLER(lambda _d, _e: 0)      # um menu pode sumir entre listar e consultar


def load(name):
    return ctypes.CDLL(ctypes.util.find_library(name) or f"lib{name}.so")


def x11():
    lib = load("X11")
    d = ctypes.c_void_p
    for fn, res, args in (
            ("XOpenDisplay", d, [ctypes.c_char_p]), ("XCloseDisplay", ctypes.c_int, [d]),
            ("XDefaultRootWindow", Window, [d]), ("XFlush", ctypes.c_int, [d]), ("XSync", ctypes.c_int, [d, ctypes.c_int]),
            ("XInternAtom", Atom, [d, ctypes.c_char_p, ctypes.c_int]), ("XFree", ctypes.c_int, [ctypes.c_void_p]),
            ("XQueryTree", ctypes.c_int, [d, Window, ctypes.POINTER(Window), ctypes.POINTER(Window),
                                          ctypes.POINTER(ctypes.POINTER(Window)), ctypes.POINTER(ctypes.c_uint)]),
            ("XGetWindowAttributes", ctypes.c_int, [d, Window, ctypes.POINTER(_Attributes)]),
            ("XGetWindowProperty", ctypes.c_int,
             [d, Window, Atom, ctypes.c_long, ctypes.c_long, ctypes.c_int, Atom, ctypes.POINTER(Atom),
              ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
              ctypes.POINTER(ctypes.POINTER(Atom))]),
            ("XSetErrorHandler", ctypes.c_void_p, [ctypes.c_void_p])):
        f = getattr(lib, fn)
        f.restype, f.argtypes = res, args
    return lib


def menu_open(lib=None, display=None):
    """True se há um menu (override-redirect, tipo menu) visível na tela."""
    lib = lib or x11()
    own = display is None
    if own:
        display = lib.XOpenDisplay(None)
        if not display:
            return False
    previous = lib.XSetErrorHandler(ctypes.cast(_ignore_errors, ctypes.c_void_p))
    try:
        root = lib.XDefaultRootWindow(display)
        wanted = {lib.XInternAtom(display, name.encode(), False) for name in MENU_TYPES}
        type_atom = lib.XInternAtom(display, b"_NET_WM_WINDOW_TYPE", False)
        r, parent = Window(), Window()
        children, count = ctypes.POINTER(Window)(), ctypes.c_uint()
        if not lib.XQueryTree(display, root, ctypes.byref(r), ctypes.byref(parent), ctypes.byref(children),
                              ctypes.byref(count)):
            return False
        try:
            for i in range(count.value - 1, -1, -1):        # de cima para baixo
                attrs = _Attributes()
                if not lib.XGetWindowAttributes(display, children[i], ctypes.byref(attrs)):
                    continue
                if attrs.map_state != _IS_VIEWABLE or not attrs.override_redirect:
                    continue
                if attrs.x + attrs.width <= 0 or attrs.y + attrs.height <= 0:
                    continue
                kind, fmt = Atom(), ctypes.c_int()
                n, after = ctypes.c_ulong(), ctypes.c_ulong()
                data = ctypes.POINTER(Atom)()
                if lib.XGetWindowProperty(display, children[i], type_atom, 0, 8, False, _XA_ATOM, ctypes.byref(kind),
                                          ctypes.byref(fmt), ctypes.byref(n), ctypes.byref(after),
                                          ctypes.byref(data)) or not data:
                    continue
                found = any(data[j] in wanted for j in range(n.value))
                lib.XFree(data)
                if found:
                    return True
            return False
        finally:
            if children:
                lib.XFree(children)
    finally:
        lib.XSync(display, False)
        lib.XSetErrorHandler(previous)
        if own:
            lib.XCloseDisplay(display)


def press_escape():
    """Envia Esc ao programa que está com o teclado (XTEST). False se não foi possível."""
    try:
        lib, xtst = x11(), load("Xtst")
    except OSError:
        return False
    display = lib.XOpenDisplay(None)
    if not display:
        return False
    try:
        lib.XKeysymToKeycode.restype = ctypes.c_ubyte
        lib.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        code = lib.XKeysymToKeycode(display, 0xff1b)
        xtst.XTestFakeKeyEvent(display, code, 1, 0)
        xtst.XTestFakeKeyEvent(display, code, 0, 0)
        lib.XFlush(display)
        return True
    finally:
        lib.XCloseDisplay(display)
