"""Captura X11 com exclusão da barra de gravação via XShm + XComposite + XRender + XFixes.

Permite manter a barra de controles visível na tela (como no Windows 11) sem que ela — nem sua
sombra do compositor — apareça no vídeo gravado, recompondo apenas a pequena área sob a barra a
partir das pixmaps originais das janelas abaixo dela e enviando os quadros `bgr0` ao FFmpeg.
"""
import ctypes
import os
import signal
import sys
import time

_IPC_PRIVATE = 0
_IPC_CREAT = 0o1000
_IPC_RMID = 0
_ZPIXMAP = 2
_PICT_OP_SRC = 1
_PICT_OP_OVER = 3
_ALL_PLANES = 0xFFFFFFFF
_IS_VIEWABLE = 2
_INPUT_OUTPUT = 1
SHADOW_PAD = 24

_PR_SET_PDEATHSIG = 1
try:
    _prctl = ctypes.CDLL(None, use_errno=True).prctl
except (OSError, AttributeError):
    _prctl = None


class _XShmSegmentInfo(ctypes.Structure):
    _fields_ = [
        ("shmseg", ctypes.c_ulong),
        ("shmid", ctypes.c_int),
        ("shmaddr", ctypes.c_void_p),
        ("readOnly", ctypes.c_int),
    ]


class _XImage(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_int), ("height", ctypes.c_int), ("xoffset", ctypes.c_int), ("format", ctypes.c_int),
        ("data", ctypes.c_void_p), ("byte_order", ctypes.c_int), ("bitmap_unit", ctypes.c_int),
        ("bitmap_bit_order", ctypes.c_int), ("bitmap_pad", ctypes.c_int), ("depth", ctypes.c_int),
        ("bytes_per_line", ctypes.c_int), ("bits_per_pixel", ctypes.c_int),
        ("red_mask", ctypes.c_ulong), ("green_mask", ctypes.c_ulong), ("blue_mask", ctypes.c_ulong),
        ("obdata", ctypes.c_void_p),
    ]


class _XWindowAttributes(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int), ("y", ctypes.c_int), ("width", ctypes.c_int), ("height", ctypes.c_int),
        ("border_width", ctypes.c_int), ("depth", ctypes.c_int), ("visual", ctypes.c_void_p),
        ("root", ctypes.c_ulong), ("c_class", ctypes.c_int), ("bit_gravity", ctypes.c_int),
        ("win_gravity", ctypes.c_int), ("backing_store", ctypes.c_int), ("backing_planes", ctypes.c_ulong),
        ("backing_pixel", ctypes.c_ulong), ("save_under", ctypes.c_int), ("colormap", ctypes.c_ulong),
        ("map_installed", ctypes.c_int), ("map_state", ctypes.c_int), ("all_event_masks", ctypes.c_long),
        ("your_event_mask", ctypes.c_long), ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", ctypes.c_int), ("screen", ctypes.c_void_p),
    ]


class _XFixesCursorImage(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_short), ("y", ctypes.c_short),
        ("width", ctypes.c_ushort), ("height", ctypes.c_ushort),
        ("xhot", ctypes.c_ushort), ("yhot", ctypes.c_ushort),
        ("serial", ctypes.c_ulong),
        ("pixels", ctypes.POINTER(ctypes.c_ulong)),
        ("atom", ctypes.c_ulong),
        ("name", ctypes.c_char_p),
    ]


class _XRenderColor(ctypes.Structure):
    _fields_ = [("red", ctypes.c_ushort), ("green", ctypes.c_ushort), ("blue", ctypes.c_ushort), ("alpha", ctypes.c_ushort)]


class _XRectangle(ctypes.Structure):
    _fields_ = [("x", ctypes.c_short), ("y", ctypes.c_short), ("width", ctypes.c_ushort), ("height", ctypes.c_ushort)]


def _load_libs():
    libc = ctypes.CDLL("libc.so.6")
    x11 = ctypes.CDLL("libX11.so.6")
    xext = ctypes.CDLL("libXext.so.6")
    xcomp = ctypes.CDLL("libXcomposite.so.1")
    xren = ctypes.CDLL("libXrender.so.1")
    try:
        xfix = ctypes.CDLL("libXfixes.so.3")
    except OSError:
        xfix = None

    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XDefaultVisual.restype = ctypes.c_void_p
    x11.XCreatePixmap.restype = ctypes.c_ulong
    x11.XInternAtom.restype = ctypes.c_ulong
    x11.XGetSelectionOwner.restype = ctypes.c_ulong
    xext.XShmCreateImage.restype = ctypes.POINTER(_XImage)
    libc.shmat.restype = ctypes.c_void_p
    xcomp.XCompositeNameWindowPixmap.restype = ctypes.c_ulong
    xren.XRenderFindVisualFormat.restype = ctypes.c_void_p
    xren.XRenderCreatePicture.restype = ctypes.c_ulong
    if xfix is not None:
        xfix.XFixesGetCursorImage.restype = ctypes.POINTER(_XFixesCursorImage)
    return libc, x11, xext, xcomp, xren, xfix


_CAP_CACHE = {}


def can_exclude_windows():
    """True se há compositor X11 ativo e extensões XShm/XComposite/XRender em 24/32 bits."""
    disp = os.environ.get("DISPLAY", "")
    if not disp:
        return False
    if disp in _CAP_CACHE:
        return _CAP_CACHE[disp]
    ok = False
    try:
        _libc, x11, xext, xcomp, xren, _xfix = _load_libs()
        dpy = x11.XOpenDisplay(disp.encode("utf-8"))
        if dpy:
            try:
                scr = x11.XDefaultScreen(dpy)
                depth = x11.XDefaultDepth(dpy, scr)
                cm_atom = x11.XInternAtom(dpy, f"_NET_WM_CM_S{scr}".encode("ascii"), False)
                has_cm = bool(cm_atom and x11.XGetSelectionOwner(dpy, cm_atom))
                ev, er = ctypes.c_int(), ctypes.c_int()
                has_shm = bool(xext.XShmQueryExtension(dpy))
                has_comp = bool(xcomp.XCompositeQueryExtension(dpy, ctypes.byref(ev), ctypes.byref(er)))
                has_ren = bool(xren.XRenderQueryExtension(dpy, ctypes.byref(ev), ctypes.byref(er)))
                ok = has_cm and has_shm and has_comp and has_ren and depth in (24, 32)
            finally:
                x11.XCloseDisplay(dpy)
    except OSError:
        ok = False
    _CAP_CACHE[disp] = ok
    return ok


def rects_overlap(a, b, pad=0):
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw + pad and ax + aw > bx - pad and ay < by + bh + pad and ay + ah > by - pad


def _alloc_shm(libc, x11, xext, dpy, vis, depth, w, h):
    shm = _XShmSegmentInfo()
    img = xext.XShmCreateImage(dpy, vis, depth, _ZPIXMAP, None, ctypes.byref(shm), w, h)
    if not img:
        raise RuntimeError("x11_grab: xshm_create_image failed")
    bpl = img.contents.bytes_per_line
    size = bpl * h
    shmid = libc.shmget(_IPC_PRIVATE, size, _IPC_CREAT | 0o600)
    if shmid == -1:
        x11.XDestroyImage(img)
        raise RuntimeError("x11_grab: shmget failed")
    addr = libc.shmat(shmid, None, 0)
    libc.shmctl(shmid, _IPC_RMID, None)
    if not addr or addr == ctypes.c_void_p(-1).value:
        x11.XDestroyImage(img)
        raise RuntimeError("x11_grab: shmat failed")
    shm.shmid = shmid
    shm.shmaddr = addr
    shm.readOnly = 0
    img.contents.data = addr
    xext.XShmAttach(dpy, ctypes.byref(shm))
    return shm, img, bpl, size


def _free_shm(libc, x11, xext, dpy, shm, img):
    xext.XShmDetach(dpy, ctypes.byref(shm))
    libc.shmdt(shm.shmaddr)
    img.contents.data = None
    x11.XDestroyImage(img)


def _grab_loop(rx, ry, rw, rh, fps, bar_xid, exclude_xids, out_fd):
    libc, x11, xext, xcomp, xren, xfix = _load_libs()
    dpy = x11.XOpenDisplay(None)
    if not dpy:
        raise RuntimeError("x11_grab: xopen_display failed")
    scr = x11.XDefaultScreen(dpy)
    root = x11.XDefaultRootWindow(dpy)
    vis = x11.XDefaultVisual(dpy, scr)
    depth = x11.XDefaultDepth(dpy, scr)

    err_cb = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)(lambda _d, _e: 0)
    x11.XSetErrorHandler(err_cb)

    shm, img, bpl, size = _alloc_shm(libc, x11, xext, dpy, vis, depth, rw, rh)
    fmt_root = xren.XRenderFindVisualFormat(dpy, vis)
    patch_state = None
    black = _XRenderColor(0, 0, 0, 0xFFFF)
    packed = (bpl == rw * 4)
    row_bytes = rw * 4
    frame_buf = bytearray(row_bytes * rh)
    mv_shm = (ctypes.c_ubyte * size).from_address(shm.shmaddr)

    cursor_pixels = []
    last_cursor_serial = None

    def draw_cursor(buf):
        nonlocal cursor_pixels, last_cursor_serial
        if xfix is None:
            return
        ci_ptr = xfix.XFixesGetCursorImage(dpy)
        if not ci_ptr:
            return
        try:
            ci = ci_ptr.contents
            cw, ch = ci.width, ci.height
            if cw <= 0 or ch <= 0:
                return
            cx, cy = ci.x - ci.xhot - rx, ci.y - ci.yhot - ry
            if cx >= rw or cy >= rh or cx + cw <= 0 or cy + ch <= 0:
                return
            if ci.serial != last_cursor_serial:
                raw = ci.pixels
                pts = []
                for idx in range(cw * ch):
                    px = raw[idx] & 0xFFFFFFFF
                    a = (px >> 24) & 0xFF
                    if a:
                        pts.append((idx % cw, idx // cw, px & 0xFF, (px >> 8) & 0xFF, (px >> 16) & 0xFF, a))
                cursor_pixels = pts
                last_cursor_serial = ci.serial
        finally:
            x11.XFree(ci_ptr)

        for px_x, px_y, cb, cg, cr, ca in cursor_pixels:
            dx = cx + px_x
            dy = cy + px_y
            if 0 <= dx < rw and 0 <= dy < rh:
                off = dy * row_bytes + dx * 4
                if ca == 255:
                    buf[off] = cb
                    buf[off + 1] = cg
                    buf[off + 2] = cr
                else:
                    inv = 255 - ca
                    buf[off] = min(255, cb + (buf[off] * inv + 127) // 255)
                    buf[off + 1] = min(255, cg + (buf[off + 1] * inv + 127) // 255)
                    buf[off + 2] = min(255, cr + (buf[off + 2] * inv + 127) // 255)

    def ensure_patch(pw, ph):
        nonlocal patch_state
        if patch_state and patch_state[0] == pw and patch_state[1] == ph:
            return patch_state
        if patch_state:
            _, _, pm, pic, p_shm, p_img, _, _ = patch_state
            xren.XRenderFreePicture(dpy, pic)
            x11.XFreePixmap(dpy, pm)
            _free_shm(libc, x11, xext, dpy, p_shm, p_img)
        pm = x11.XCreatePixmap(dpy, root, pw, ph, depth)
        pic = xren.XRenderCreatePicture(dpy, pm, fmt_root, 0, None)
        p_shm, p_img, pbpl, psize = _alloc_shm(libc, x11, xext, dpy, vis, depth, pw, ph)
        patch_state = (pw, ph, pm, pic, p_shm, p_img, pbpl, psize)
        return patch_state

    period = 1.0 / fps
    next_t = time.monotonic()
    running = True

    def stop_sig(_s, _f):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop_sig)
    signal.signal(signal.SIGINT, stop_sig)

    try:
        while running:
            xext.XShmGetImage(dpy, root, img, rx, ry, _ALL_PLANES)
            if packed:
                frame_buf[:] = mv_shm
            else:
                for row in range(rh):
                    frame_buf[row * row_bytes:(row + 1) * row_bytes] = mv_shm[row * bpl:row * bpl + row_bytes]

            bar_attr = _XWindowAttributes()
            if bar_xid and x11.XGetWindowAttributes(dpy, bar_xid, ctypes.byref(bar_attr)) and bar_attr.map_state == _IS_VIEWABLE:
                px0 = max(rx, bar_attr.x - SHADOW_PAD)
                py0 = max(ry, bar_attr.y - SHADOW_PAD)
                px1 = min(rx + rw, bar_attr.x + bar_attr.width + SHADOW_PAD)
                py1 = min(ry + rh, bar_attr.y + bar_attr.height + SHADOW_PAD)
                if px1 > px0 and py1 > py0:
                    pw, ph = px1 - px0, py1 - py0
                    _, _, pm, pic, p_shm, p_img, pbpl, psize = ensure_patch(pw, ph)
                    rect = _XRectangle(0, 0, pw, ph)
                    xren.XRenderFillRectangles(dpy, _PICT_OP_SRC, pic, ctypes.byref(black), ctypes.byref(rect), 1)
                    root_ret = ctypes.c_ulong()
                    parent_ret = ctypes.c_ulong()
                    children_ptr = ctypes.POINTER(ctypes.c_ulong)()
                    nchildren = ctypes.c_uint()
                    if x11.XQueryTree(dpy, root, ctypes.byref(root_ret), ctypes.byref(parent_ret),
                                      ctypes.byref(children_ptr), ctypes.byref(nchildren)):
                        for i in range(nchildren.value):
                            w = children_ptr[i]
                            if w in exclude_xids:
                                continue
                            attr = _XWindowAttributes()
                            if (not x11.XGetWindowAttributes(dpy, w, ctypes.byref(attr))
                                    or attr.map_state != _IS_VIEWABLE or attr.c_class != _INPUT_OUTPUT):
                                continue
                            if attr.x >= px1 or attr.y >= py1 or attr.x + attr.width <= px0 or attr.y + attr.height <= py0:
                                continue
                            wpm = xcomp.XCompositeNameWindowPixmap(dpy, w)
                            if not wpm:
                                continue
                            fmt = xren.XRenderFindVisualFormat(dpy, attr.visual)
                            if fmt:
                                wpic = xren.XRenderCreatePicture(dpy, wpm, fmt, 0, None)
                                if wpic:
                                    ix0, iy0 = max(px0, attr.x), max(py0, attr.y)
                                    ix1, iy1 = min(px1, attr.x + attr.width), min(py1, attr.y + attr.height)
                                    op = _PICT_OP_OVER if attr.depth == 32 else _PICT_OP_SRC
                                    xren.XRenderComposite(dpy, op, wpic, 0, pic,
                                                          ix0 - attr.x, iy0 - attr.y, 0, 0,
                                                          ix0 - px0, iy0 - py0, ix1 - ix0, iy1 - iy0)
                                    xren.XRenderFreePicture(dpy, wpic)
                            x11.XFreePixmap(dpy, wpm)
                        x11.XFree(children_ptr)
                    xext.XShmGetImage(dpy, pm, p_img, 0, 0, _ALL_PLANES)
                    mv_patch = (ctypes.c_ubyte * psize).from_address(p_shm.shmaddr)
                    dst_ox = (px0 - rx) * 4
                    pw4 = pw * 4
                    for row in range(ph):
                        doff = (py0 - ry + row) * row_bytes + dst_ox
                        soff = row * pbpl
                        frame_buf[doff:doff + pw4] = mv_patch[soff:soff + pw4]

            draw_cursor(frame_buf)

            now = time.monotonic()
            mv_out = memoryview(frame_buf)
            while next_t <= now + 0.002 and running:
                try:
                    written = 0
                    while written < len(mv_out):
                        written += os.write(out_fd, mv_out[written:])
                except BrokenPipeError:
                    running = False
                    break
                next_t += period
            if not running:
                break
            sleep_for = next_t - time.monotonic()
            if sleep_for > 0:
                time.sleep(sleep_for)
    finally:
        if patch_state:
            _, _, pm, pic, p_shm, p_img, _, _ = patch_state
            xren.XRenderFreePicture(dpy, pic)
            x11.XFreePixmap(dpy, pm)
            _free_shm(libc, x11, xext, dpy, p_shm, p_img)
        _free_shm(libc, x11, xext, dpy, shm, img)
        x11.XCloseDisplay(dpy)


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if _prctl is not None:
        _prctl(_PR_SET_PDEATHSIG, signal.SIGTERM, 0, 0, 0)
    rx, ry, rw, rh, fps, bar_xid = [int(a) for a in args[:6]]
    exclude_xids = {int(x) for x in args[6].split(",") if x} if len(args) > 6 else set()
    _grab_loop(rx, ry, rw, rh, fps, bar_xid, exclude_xids, sys.stdout.fileno())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
