# RadioTerminal - multi-mode digital HF terminal
# Copyright (C) 2026 Steinar Aanesland (LA5VNA) and contributors.
# Portions ported from fldigi and other GPL-licensed projects; upstream
# authorship is noted per file and in README.md.
#
# This program is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free Software
# Foundation, either version 3 of the License, or (at your option) any later
# version. This program is distributed WITHOUT ANY WARRANTY; without even the
# implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
# See the GNU General Public License (LICENSE) for details.

"""Built-in self-test: proves a build is complete without a radio (v176).

    radioterminal(.exe) --selftest REPORT     no window; exit 0 = every check passed
    radioterminal(.exe) --smoke-close SECONDS  window up, closes itself; exit 0 = clean

lag_exe.bat runs both on a throw-away copy of the finished program folder and
stops the build on a non-zero exit code.  A missing module never crashes the
program (every modem import is wrapped in try/except and the mode just
disappears), so only a check like this turns it into a failure.

The guard (install_guard) stops and counts every attempt to open a sound
card stream, a serial port (CAT and PTT exist only through pyserial here) or
a new process.  The one exception, and only under --smoke-close, is the audio
capture child in --synthetic mode, which opens no sound card: it is the same
Popen that failed in the exe on 13.09.2026 (WinError 50).  Listing devices and
COM ports opens nothing and is allowed.

What it does NOT prove: radio performance, a real sound card, CAT/PTT
hardware, real-time behaviour, or waterfall_monitor.exe (it opens the sound
card when it starts, so it is only checked for presence).
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
import threading
import time
import traceback
from contextlib import redirect_stdout

import numpy as np

TEXT = "SELFTEST 73"
CF = 1500.0
TAIL_CAP_S = 30.0           # real-time silence after a signal (FHSS/VGR4FSK deliver late)
WATCHDOG_S = 600.0          # a hung self-test must never hang the build
SMOKE_GRACE_S = 60.0
CW_TEXT, CW_EXPECT = "DE LA1XXX", "-.. . / .-.. .- .---- -..- -..- -..-"
# fixed stubs for the removed SoftARQ mode, always False
STUB_FLAGS = {"FEC_ARQ_AVAILABLE", "OLIVIA_AVAILABLE"}
# imported by name: PyInstaller hints whose import failure is swallowed silently,
# plus the libraries the exe must carry
EXTRA_MODULES = (
    "ifkp_psk", "fec_viterbi", "lightfhss_sync", "lightfhss_protocol",
    "wintor", "wintor_phy", "wintor_phy_v2", "wintor_link", "wintorfec",
    "wintorfec_conv", "wintorfec_phy", "rghfarq_protocol", "rghfarq_sync",
    "waterfall_id", "waterfall_id_font", "fec_fountain", "fec_harq", "hf_channel",
    "rsid", "cat_control", "com_ptt", "rt_capture", "sounddevice", "soundfile",
    "serial", "serial.tools.list_ports", "scipy.signal",
)
# (module, function) link-layer and codec self-checks that already exist
SELF_CHECKS = (
    ("hf_channel", "_self_check"), ("rghf_modem", "_self_check"),
    ("rghfarq_protocol", "_self_check"), ("rghfarq_modem", "_self_check"),
    ("wintor_link", "_self_check"), ("wintor", "_demo"), ("wintorfec", "_demo"),
    ("wintorfec_conv", "_demo"), ("wintorfec_phy", "_demo"), ("wintorfec_modem", "_demo"),
)
DOC_FILES = ("RadioTerminal_User_Manual.pdf", "RadioTerminal_Technical_Description.pdf",
             "Read_me_Changelog.txt")

blocked: list[str] = []


# ----------------------------------------------------------------------
#  Guard
# ----------------------------------------------------------------------

def _deny(what):
    def deny(*_a, **_k):
        blocked.append(what)
        raise RuntimeError(f"SELFTEST guard: {what} is forbidden")
    return deny


def _is_synthetic_capture(argv):
    return "--synthetic" in argv and ("--capture" in argv
                                      or any(a.endswith("rt_capture.py") for a in argv))


def install_guard(allow_capture=False):
    try:
        import sounddevice as sd
    except Exception:
        sd = None
    if sd is not None:
        for n in ("InputStream", "OutputStream", "Stream", "RawInputStream",
                  "RawOutputStream", "RawStream", "play", "rec", "playrec"):
            if hasattr(sd, n):
                setattr(sd, n, _deny(f"sounddevice.{n}"))
    try:
        import serial
    except Exception:
        serial = None
    if serial is not None:
        for n in ("Serial", "serial_for_url"):
            if hasattr(serial, n):
                setattr(serial, n, _deny(f"serial.{n}"))

    orig = subprocess.Popen._execute_child

    def execute_child(self, args, *a, **k):
        argv = [str(x) for x in args] if isinstance(args, (list, tuple)) else str(args).split()
        if allow_capture and _is_synthetic_capture(argv):
            return orig(self, args, *a, **k)
        blocked.append(f"process {' '.join(argv[:2])}")
        raise RuntimeError("SELFTEST guard: a new process is forbidden")
    subprocess.Popen._execute_child = execute_child

    import multiprocessing.process
    multiprocessing.process.BaseProcess.start = _deny("multiprocessing start")
    for n in ("system", "startfile", "spawnv", "spawnve", "spawnl", "spawnle",
              "execv", "execve", "posix_spawn", "fork"):
        if hasattr(os, n):
            setattr(os, n, _deny(f"os.{n}"))


def _watchdog(seconds, what):
    def fire():
        print(f"SELFTEST FAIL {what}: no result after {seconds:.0f} s", flush=True)
        os._exit(3)
    t = threading.Timer(seconds, fire)
    t.daemon = True
    t.start()


# ----------------------------------------------------------------------
#  Checks (each returns a detail string or raises)
# ----------------------------------------------------------------------

def check_modules(env):
    import importlib
    import config
    off = sorted(k for k, v in env.items()
                 if k.endswith("_AVAILABLE") and k not in STUB_FLAGS and v is False)
    assert not off, f"not available: {', '.join(off)}"
    names = set(EXTRA_MODULES)
    names |= {d["module"] for d in config.FEC_DESCRIPTORS.values()}
    names |= {c["engine"]["module"] for c in config.RSID_MODE_REGISTRY.values() if c.get("engine")}
    missing = []
    for n in sorted(names):
        try:
            importlib.import_module(n)
        except Exception as e:
            missing.append(f"{n} ({type(e).__name__}: {e})")
    assert not missing, "import failed: " + "; ".join(missing)
    return f"{len(names)} modules"


def _rsid_audio(system, sr, fec):
    import config
    import rsid
    olivia_speed = str(getattr(config, "OLIVIA_SPEED_MODE", "8/250"))
    if system == "OLIVIA" and fec == "WALSH":
        fec = ""   # Olivia WALSH = the plain fldigi speed code, sent once (as the app does)
    a = rsid.make_rsid_audio(system, CF, sr, float(getattr(config, "RSID_AMPLITUDE", 0.8)),
                             olivia_speed, fec_type=fec)
    assert a is not None, f"no RSID audio for {system}/{fec}"
    code = rsid.get_rsid_for_system(system, olivia_speed, fec_type=fec)[0]
    gap = float(config.RSID_MODE_REGISTRY.get(system, {}).get("post_gap", 2.0))
    return np.concatenate([a, np.zeros(int(sr * gap), np.float32)]).astype(np.float32), code


def _rsid_codes(sig, sr):
    import rsid
    found = []
    dec = rsid.RSIDDecoder(input_sr=sr, callback=lambda n, c, f: found.append(c),
                           wide_search=True, center_freq=CF, hamming_resolution=3)
    for i in range(0, len(sig) - 2048 + 1, 2048):
        dec.feed(sig[i:i + 2048])
    return found


def _feed(modem, sig, block, sr):
    """Feed the signal, then silence at real-time pace until text comes (FHSS, VGR4FSK)."""
    out = []
    for i in range(0, len(sig) - block + 1, block):
        t = modem.process_buffer(sig[i:i + block])
        if t:
            out.append(t)
    silence = np.zeros(block, np.float32)
    t0 = time.time()
    while not out and time.time() - t0 < TAIL_CAP_S:
        t = modem.process_buffer(silence)
        if t:
            out.append(t)
        time.sleep(block / sr)
    return "".join(out)


def _loopback(system, sr, fec, make_tx, run_rx):
    rs, code = _rsid_audio(system, sr, fec)
    sig = np.concatenate([np.zeros(int(sr * 0.3), np.float32), rs,
                          np.asarray(make_tx(), np.float32), np.zeros(int(sr * 2.0), np.float32)])
    codes = _rsid_codes(sig, sr)
    assert code in codes, f"RSID {code} not detected (got {codes})"
    text = run_rx(sig)
    norm = "".join(ch for ch in (text or "").casefold() if ch.isalnum())
    want = "".join(ch for ch in TEXT.casefold() if ch.isalnum())
    assert want in norm, f"text not decoded (got {text!r})"
    return f"RSID {code}, text OK, {len(sig) / sr:.1f} s of audio"


def _standard(system, factory, sr, fec, sym_block=False):
    def rx(sig):
        m = factory()
        b = int(getattr(m, "samples_per_symbol", 0) or 1536) if sym_block else 1536
        return _feed(m, sig, b, sr)
    return lambda: _loopback(system, sr, fec, lambda: factory().modulate(TEXT), rx)


def mode_checks():
    """(name, fn) per non-ARQ mode; the method of tests/_test_all_modes_rsid.py."""
    import config

    def scamp():
        from scamp_modem import ScampHfModem, AudioConfig
        mk = lambda: ScampHfModem(AudioConfig(sample_rate=48000, center_freq_hz=CF, mode="fsk"))
        tx = mk()

        def rx(sig):
            m = mk()
            m.set_resync_repeat(3, 1)
            out = []
            for i in range(0, len(sig) - 1536 + 1, 1536):
                out.extend(m.process_audio_block(sig[i:i + 1536]))
            return "".join(chr(b) for b in out if 32 <= b < 127)
        return _loopback("SCAMP", 48000, "GOLAY", lambda: tx.frames_to_audio(tx.text_to_frames(TEXT)), rx)

    def olivia():
        from olivia_modem import OliviaModem
        return _standard("OLIVIA", lambda: OliviaModem(config_obj=config), 48000, "WALSH")()

    def css():
        from css_modem import CSSModem
        sf = int(getattr(config, "CSS_SPREADING_FACTOR", 7))
        return _standard("CSS", lambda: CSSModem(config_obj=config), 48000, f"SF{sf}_RS")()

    def fhss():
        from fhss_modem import FHSSModem
        return _standard("FHSS", lambda: FHSSModem(config_obj=config), 48000, "RS", True)()

    def fhss8():
        from fhss_modem import FHSSModem
        from rt_config_defaults import _build_fhss8_config
        return _standard("FHSS8", lambda: FHSSModem(config_obj=_build_fhss8_config(config)),
                         48000, "RS", True)()

    def ifkp():
        from ifkp_modem import IFKPModem
        return _standard("IFKP", lambda: IFKPModem(config_obj=config), 48000, "VITERBI")()

    def bs():
        from bs_modem import BSModem
        return _standard("BITSCHREIBER", lambda: BSModem(config_obj=config), 48000, "OOK")()

    def rattlegram():
        from rattlegram_modem import RattlegramModem
        sr = int(getattr(config, "RATTLEGRAM_SAMPLE_RATE", 48000))
        return _standard("RATTLEGRAM", lambda: RattlegramModem(config), sr, "POLAR", True)()

    def rghf():
        from rghf_modem import RGHFModem
        sr = int(getattr(config, "RGHF_SAMPLE_RATE", 48000))
        return _standard("RGHF", lambda: RGHFModem(config), sr, "POLAR", True)()

    def vgr4fsk():
        from vgr4fsk_modem import VGR4FSKModem
        return _standard("VGR4FSK", lambda: VGR4FSKModem(config_obj=config), 48000, "VGR", True)()

    def rtty():
        from rtty_modem import RTTYModem
        return _standard("RTTY", lambda: RTTYModem(config_obj=config),
                         int(getattr(config, "RTTY_SAMPLE_RATE", 44100)),
                         str(getattr(config, "RTTY_FEC_MODE", "NONE")).upper())()

    def lightfhss():
        from lightfhss_modem import LightFHSSModem
        sr = int(getattr(config, "LIGHTFHSS_SAMPLE_RATE", 48000))

        def rx(sig):
            m = LightFHSSModem(center_freq=CF, sample_rate=sr)
            out = []
            m.set_rx_callback(lambda t, crc, fec: out.append(t))
            b = int(sr * 0.02)
            for i in range(0, len(sig) - b + 1, b):
                m.process_audio_block(sig[i:i + b])
            return "".join(out)
        return _loopback("LIGHTFHSS", sr, "RS",
                         lambda: LightFHSSModem(center_freq=CF, sample_rate=sr).modulate(TEXT)[0], rx)

    return [("mode SCAMP", scamp), ("mode OLIVIA", olivia), ("mode CSS", css),
            ("mode FHSS", fhss), ("mode FHSS8", fhss8), ("mode IFKP", ifkp),
            ("mode BITSCHREIBER", bs), ("mode RATTLEGRAM", rattlegram), ("mode RGHF", rghf),
            ("mode VGR4FSK", vgr4fsk), ("mode RTTY", rtty), ("mode LIGHTFHSS", lightfhss)]


def _call(module, func):
    import importlib
    return lambda: getattr(importlib.import_module(module), func)() or "OK"


def check_fec(name, desc, kwargs):
    import fec_api
    h = fec_api.load_fec_handler(desc["module"], desc["class"], **kwargs)
    data = list(TEXT.encode("ascii"))
    out = fec_api.safe_decode_symbols(h, h.encode_bytes(data))
    assert bytes(out[:len(data)]) == bytes(data), f"{name}: decoded {bytes(out[:len(data)])!r}"
    return f"{desc['module']}.{desc['class']} round trip OK"


def check_cw(gen, wpm):
    """CW-ID audio: tone at 1500 Hz and the on/off pattern of the Morse text."""
    sr = 48000
    a = np.asarray(gen(None, CW_TEXT, sr, CF, 0.5), np.float32)
    assert a.size, "no CW audio"
    peak = np.argmax(np.abs(np.fft.rfft(a))) * sr / a.size
    assert abs(peak - CF) < 5.0, f"tone at {peak:.1f} Hz"
    on = (np.abs(a[: a.size // 48 * 48]).reshape(-1, 48).max(axis=1) > 0.05).astype(int)  # 1 ms frames
    edges = np.flatnonzero(np.diff(on)) + 1
    runs = [(int(r[0]), len(r)) for r in np.split(on, edges)][1:-1]  # drop lead/trail silence
    dot = 1200.0 / wpm
    got = ""
    for state, ms in runs:
        if state:
            got += "." if ms < 2 * dot else "-"
        elif ms >= 5 * dot:
            got += " / "
        elif ms >= 2 * dot:
            got += " "
    assert got == CW_EXPECT, f"Morse {got!r}, expected {CW_EXPECT!r}"
    return f"{CW_TEXT!r} at {wpm} wpm, tone {peak:.1f} Hz"


def check_files(env):
    if not getattr(sys, "frozen", False):
        return "SKIP (not frozen: exe folder checks run in the exe only)"
    d = os.path.dirname(sys.executable)
    want = os.path.join(d, "config.py")
    assert os.path.isfile(want), "config.py missing next to the exe"
    loaded = os.path.abspath(str(env.get("config_path") or ""))
    assert os.path.normcase(loaded) == os.path.normcase(want), f"config loaded from {loaded}"
    assert os.path.isfile(os.path.join(d, "waterfall_monitor.exe")), "waterfall_monitor.exe missing"
    have = [f for f in DOC_FILES if os.path.isfile(os.path.join(d, f))]
    # the backup build ships both PDFs but never a changelog (bygg_etter_jobb.py stops on one in All_File)
    assert len(have) in (0, len(DOC_FILES)) or set(DOC_FILES) - set(have) == {"Read_me_Changelog.txt"}, \
        f"docs incomplete: missing {', '.join(sorted(set(DOC_FILES) - set(have)))}"
    return f"config.py loaded from the exe folder, waterfall_monitor.exe, docs {len(have)}/{len(DOC_FILES)}"


def check_tcl():
    import tkinter
    return f"Tcl {tkinter.Tcl().eval('info patchlevel')}"


# ----------------------------------------------------------------------
#  Runners
# ----------------------------------------------------------------------

def _run_checks(checks):
    results = []
    for name, fn in checks:
        buf = io.StringIO()
        t = time.perf_counter()
        try:
            with redirect_stdout(buf):
                detail, ok = str(fn()), True
        except Exception as e:
            ok = False
            tail = (buf.getvalue() + traceback.format_exc()).strip().splitlines()[-6:]
            detail = f"{type(e).__name__}: {e} | " + " / ".join(x.strip() for x in tail)
        line = f"{'PASS' if ok else 'FAIL'} {name} ({time.perf_counter() - t:.1f} s) {detail}"
        print(line, flush=True)
        results.append((ok, line))
    return results


def _finish(results, t0, report_path, title):
    n_fail = sum(1 for ok, _ in results if not ok)
    lines = [title] + [line for _, line in results]
    lines += [f"blocked attempts: {len(blocked)}" + (f" ({'; '.join(blocked)})" if blocked else "")]
    ok = n_fail == 0 and not blocked
    lines.append(f"SELFTEST {'PASS' if ok else 'FAIL'}  checks={len(results)} failed={n_fail} "
                 f"blocked={len(blocked)} time={time.perf_counter() - t0:.1f} s")
    print("\n".join(lines[-2:]), flush=True)
    if report_path:
        with open(report_path, "w", encoding="ascii", errors="replace") as f:
            f.write("\n".join(lines) + "\n")
    return 0 if ok else 1


def run_selftest(report_path, env):
    """--selftest: every check without a window. env = radioterminal's globals()."""
    t0 = time.perf_counter()
    install_guard(allow_capture=False)
    _watchdog(WATCHDOG_S, "--selftest")
    import config
    gui = env.get("RadioTerminalGui")
    checks = [("guard installed", lambda: "audio, serial and process starts blocked"),
              ("modules", lambda: check_modules(env))]
    checks += mode_checks()
    checks += [(f"self-check {m}.{f}", _call(m, f)) for m, f in SELF_CHECKS]
    checks += [(f"FEC {n}", (lambda n=n, d=d: check_fec(n, d, config.OLIVIA_FEC_PRESET_KWARGS.get(n, {}))))
               for n, d in config.FEC_DESCRIPTORS.items()]
    checks += [("CW-ID", lambda: check_cw(gui._generate_cw_audio,
                                          int(getattr(config, "CW_DEFAULT_WPM", 20) or 20))),
               ("Tcl/Tk data", check_tcl),
               ("exe folder", lambda: check_files(env))]
    title = (f"RadioTerminal self-test, version {env.get('APP_VERSION')} {env.get('APP_VERSION_DATE')}, "
             f"{'exe ' + sys.executable if getattr(sys, 'frozen', False) else 'source'}")
    print(title, flush=True)
    return _finish(_run_checks(checks), t0, report_path, title)


def smoke_refusal(env):
    """--smoke-close must never load or overwrite real station settings."""
    d = (os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
         else os.path.dirname(os.path.abspath(str(env.get("__file__")))))
    f = os.path.join(d, ".radioterminal_settings.json")
    return f"SELFTEST FAIL --smoke-close: {f} exists (run it only on a throw-away copy)" \
        if os.path.exists(f) else ""


def arm_smoke_close(root, app, seconds, env):
    """--smoke-close: the window is built as normal; after `seconds` check and close it."""
    t0 = time.perf_counter()
    errors = []
    root.report_callback_exception = lambda et, ev, tb: errors.append(
        "Tk callback: " + "".join(traceback.format_exception_only(et, ev)).strip())
    threading.excepthook = lambda a: errors.append(
        f"thread {a.thread.name if a.thread else '?'}: {a.exc_type.__name__}: {a.exc_value}")
    _watchdog(seconds + SMOKE_GRACE_S, "--smoke-close")

    def capture_child():
        import rt_capture
        cs = rt_capture.CaptureStream(lambda *a, **k: None, 0, 48000, 960, synthetic=True)
        try:
            cs.start()
            assert cs.alive, "capture child not running after ready"
            return f"synthetic capture child started (pid {cs.pid}) and opened"
        finally:
            cs.close()

    def debug_log():
        with open(app._debug_log_file, encoding="utf-8", errors="replace") as f:
            first = f.readline()
        assert first.startswith("RadioTerminal started from"), f"_debug.log starts {first!r}"
        return "_debug.log written"

    def title():
        want = f"Version: {env.get('APP_VERSION')}"
        assert want in root.title(), f"title {root.title()!r}"
        return root.title()

    def no_errors():
        assert not errors, "; ".join(errors)
        return "no Tk or thread errors"

    def finish():
        checks = [("modules", lambda: check_modules(env)), ("window title", title),
                  ("debug log", debug_log), ("capture child (c-2)", capture_child),
                  ("errors while the window ran", no_errors)]
        rc = _finish(_run_checks(checks), t0, None, "RadioTerminal window smoke test")
        try:
            app.on_closing()      # the normal close path; it ends with sys.exit(0)
        except SystemExit:
            pass
        raise SystemExit(rc)

    root.after(int(seconds * 1000), finish)
