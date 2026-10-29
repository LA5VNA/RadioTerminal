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

"""Audio capture in its own process (v125).

Why a process.  PortAudio calls the receive callback every 20 ms on its own
thread, and that thread has to take the Python interpreter lock before it can
run a single line.  While a station receives, two of its threads are always
CPU-bound (the RSID search worker and the Tk main loop) and the RX worker joins
them for 0.2-1.8 s at every DI decode step.  With two or three busy threads
CPython's lock handoff leaves the callback waiting 100-600 ms although the CPU
is free (measured: in-process probe 1 busy thread = 0 stalls, 2 =
max 154 ms, 3 = 393 ms; kernel trace: scheduling latency <= 8 ms, the callback
thread absent on lock waits).  PortAudio holds about 100 ms of input on this
host and throws the rest away: "input overflow - AUDIO WAS LOST".

This module owns the InputStream in a process of its own.  That process has
one Python thread that ever competes for its lock (the pipe writer, blocked in
write() most of the time), so the callback runs on time; the callback copies
the block into a queue and returns.  The queue holds up to MAX_BUFFER_S of
audio, so the station may be late by seconds without losing a sample.  The
station reads the blocks from the pipe on an ordinary thread and calls the
same audio callback it used to hand to sd.InputStream.

Wire format, child -> station (stdout, binary), one record per block:
    HEADER = struct '<dII' : time.perf_counter() at capture,
                             PortAudio status flags (0 = clean),
                             frames
    then frames * float32 samples (mono).
A record with frames == 0 means "stream open" and is sent after every open
(start and each resume), so the station knows the device is live.
time.perf_counter() is QueryPerformanceCounter on Windows and CLOCK_MONOTONIC
elsewhere - the same clock in both processes - so the station's
_audio_cb_health measures the CAPTURE gaps, not the station's own lateness.

Commands, station -> child (stdin, text lines):
    P  pause: close the device (the station transmits; virtual audio cable and half-
       duplex codecs want the input released), the process stays up
    R  resume: reopen the device, then send the "stream open" record
    C <samplerate> <blocksize> <latency>  reconfigure (v158): close the
       device, reopen it with these parameters, then send the "stream open"
       record.  This is how a mode switch reuses the process: a new process
       costs ~1.0 s (measured with --synthetic, before the device
       opens) and the station waited for it on the Tk thread, so every
       RSID-triggered switch froze the GUI and heard nothing for that long.
    EOF (station closed stdin, or died): close the device and exit.
A write error on stdout (the station is gone) ends the process at once.

--synthetic replaces the sound card with a 20 ms timer whose block k holds
the value k in every sample - a test can run the
whole path (process, pipe, pause/resume, buffering under lock contention)
without a device.

Station side: CaptureStream(callback, device, samplerate, blocksize, latency,
device_name) with start() / stop() / close() shaped like sd.InputStream, so
radioterminal.py's stop and pause code stays as it was.  stop() PAUSES (the
process lives on, resume takes ~0.1 s like the old reopen); close() ends it.
Which modes use it: config.AUDIO_CAPTURE_PROCESS_MODES, read by the shared
opener RadioTerminalGui._open_input (v126); VGR4FSK first (v125).  Other modes
keep the in-process sd.InputStream until they are moved deliberately.
"""

from __future__ import annotations

import argparse
import array
import os
import queue
import struct
import subprocess
import sys
import threading
import time
import traceback

# numpy is imported by the station side only (CaptureStream._read): the child
# does not need it, and leaving it out takes ~0.4 s off the process start
# (measured: python 0.1 s, numpy 0.4 s, sounddevice/PortAudio 0.8 s).

try:
    import sounddevice as sd  # type: ignore
except Exception:  # the guard test runs --synthetic without a sound card
    sd = None

HEADER = struct.Struct("<dII")
# shortcut: fixed buffer depth.  The station is late by tenths of a second
# per decode step, never by half a minute; make it a config knob if a run
# ever logs "station not reading".
MAX_BUFFER_S = 30.0
READY_TIMEOUT_S = 15.0


# ----------------------------------------------------------------------
#  Child process
# ----------------------------------------------------------------------

class _Device:
    """The real sound card: one InputStream, opened/closed on P/R."""

    def __init__(self, args, on_block):
        if sd is None:
            raise RuntimeError("sounddevice is not available")
        self.args = args
        self.on_block = on_block
        self.device = _resolve_device(args.device, args.device_name)
        self.stream = None

    def open(self):
        if self.stream is not None:
            return
        on_block = self.on_block

        def cb(indata, frames, time_info, status):
            # No I/O and no lock held for long: copy, enqueue, return.
            flags = int(getattr(status, "_flags", 0) or 0) if status else 0
            on_block(time.perf_counter(), flags, indata.tobytes())

        self.stream = sd.InputStream(
            callback=cb,
            channels=1,
            samplerate=self.args.samplerate,
            blocksize=self.args.blocksize,
            device=self.device,
            dtype="float32",
            latency=self.args.latency,
        )
        self.stream.start()

    def close(self):
        if self.stream is None:
            return
        try:
            self.stream.stop()
            self.stream.close()
        finally:
            self.stream = None


class _Synthetic:
    """--synthetic: a timer thread stands in for the sound card."""

    def __init__(self, args, on_block):
        self.period = args.blocksize / float(args.samplerate)
        self.frames = args.blocksize
        self.on_block = on_block
        self.k = 0            # block counter, continues across pause/resume
        self._stop = None
        self._thread = None

    def open(self):
        if self._thread is not None:
            return
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True)
        self._thread.start()

    def _run(self, stop):
        nxt = time.perf_counter()
        while not stop.is_set():
            nxt += self.period
            time.sleep(max(0.0, nxt - time.perf_counter()))
            block = array.array("f", [float(self.k)] * self.frames)
            self.k += 1
            self.on_block(time.perf_counter(), 0, block.tobytes())

    def close(self):
        if self._thread is None:
            return
        self._stop.set()
        self._thread.join(timeout=2.0)
        self._thread = None


def _resolve_device(index, name):
    """The station's device index, checked by name against THIS process's
    PortAudio list (the two lists match unless a device came or went in
    between; then the name decides, as _resolve_device does in the GUI)."""
    if not name:
        return index
    try:
        if sd.query_devices(index)["name"] == name:
            return index
    except Exception:
        pass
    for i, dev in enumerate(sd.query_devices()):
        if dev["name"] == name and dev["max_input_channels"] > 0:
            return i
    return index


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rt_capture",
                                 description="RadioTerminal audio capture process")
    ap.add_argument("--device", type=int, required=True)
    ap.add_argument("--device-name", default="")
    ap.add_argument("--samplerate", type=float, default=48000.0)
    ap.add_argument("--blocksize", type=int, default=960)
    ap.add_argument("--latency", default="high")
    ap.add_argument("--synthetic", action="store_true")
    args = ap.parse_args(argv)
    try:
        args.latency = float(args.latency)
    except ValueError:
        pass

    out = sys.stdout.buffer
    q: queue.SimpleQueue = queue.SimpleQueue()
    dropped = [0]

    def on_block(ts, flags, raw):
        # args.samplerate / blocksize change on a C command, so the depth is
        # computed per block (two divisions every 20 ms).
        if q.qsize() < int(MAX_BUFFER_S * args.samplerate / args.blocksize):
            q.put((ts, flags, raw))
            return
        dropped[0] += 1
        if dropped[0] in (1, 100) or dropped[0] % 1000 == 0:
            sys.stderr.write(f"[rt_capture] station not reading: {dropped[0]} block(s) "
                             f"dropped after {MAX_BUFFER_S:.0f} s of buffer\n")
            sys.stderr.flush()

    def writer():
        while True:
            ts, flags, raw = q.get()
            try:
                out.write(HEADER.pack(ts, flags, len(raw) // 4) + raw)
                out.flush()
            except OSError:          # the station is gone (BrokenPipeError)
                os._exit(0)

    threading.Thread(target=writer, daemon=True).start()

    def make_src():
        return _Synthetic(args, on_block) if args.synthetic else _Device(args, on_block)

    src = make_src()
    src.open()
    on_block(time.perf_counter(), 0, b"")          # "stream open"
    try:
        for line in sys.stdin.buffer:              # blocks without the lock
            cmd = line.strip()[:1]
            if cmd == b"P":
                src.close()
            elif cmd == b"R":
                src.open()
                on_block(time.perf_counter(), 0, b"")
            elif cmd == b"C":
                # C <samplerate> <blocksize> <latency>: the next mode's
                # parameters.  The source is rebuilt (both kinds read args
                # at construction or open) and opened again.
                sr, bs, lat = line.split()[1:4]
                src.close()
                args.samplerate = float(sr)
                args.blocksize = int(bs)
                try:
                    args.latency = float(lat)
                except ValueError:
                    args.latency = lat.decode()
                src = make_src()
                src.open()
                on_block(time.perf_counter(), 0, b"")
    finally:
        src.close()
    return 0


# ----------------------------------------------------------------------
#  Station side
# ----------------------------------------------------------------------

class CaptureStream:
    """sd.InputStream's start/stop/close over the capture process.

    callback(indata, frames, time_info, status, now=ts) is called on the
    reader thread with the same first four arguments PortAudio would pass
    (time_info is None) plus the capture-side perf_counter for
    _audio_cb_health.  stop() pauses, close() ends the process.
    """

    def __init__(self, callback, device, samplerate, blocksize, latency="high",
                 device_name="", channels=1, dtype="float32", synthetic=False):
        if channels != 1 or dtype != "float32":
            raise ValueError("rt_capture: mono float32 only")
        self._callback = callback
        self.device = device
        self.device_name = device_name or ""
        self.samplerate = float(samplerate)
        self.blocksize = int(blocksize)
        self.latency = latency
        self.synthetic = synthetic
        self._proc = None
        self._reader = None
        self._ready = threading.Event()
        self._paused = False
        self._next_callback = None       # installed by _read at the next "stream open"

    def command(self):
        if getattr(sys, "frozen", False):
            exe = [sys.executable, "--capture"]
        else:
            exe = [sys.executable, os.path.abspath(__file__)]
        cmd = exe + ["--device", str(self.device), "--device-name", self.device_name,
                     "--samplerate", repr(self.samplerate), "--blocksize", str(self.blocksize),
                     "--latency", str(self.latency)]
        if self.synthetic:
            cmd.append("--synthetic")
        return cmd

    def start(self):
        if self._proc is None:
            self._ready.clear()
            # HIGH_PRIORITY_CLASS (Windows): the capture process must be scheduled
            # every 20-64 ms whatever else the PC does.  One test run
            # showed one 251 ms gap between two of the child's callbacks (no
            # PortAudio overflow flag, 3.9 blocks of IFKP audio gone) in the first
            # seven capture-process runs - the one event the station-side design
            # cannot buffer away, so the child now outranks ordinary processes.
            # v154: the child gets an explicit stderr.  A PyInstaller exe that
            # has imported sounddevice holds an INVALID stderr handle, so a
            # Popen that inherits it dies with WinError 50 before the child
            # starts.
            # The log file keeps the child's own '[rt_capture] station not
            # reading' line; next to the exe when frozen, next to this file
            # from source (A and B keep separate files).  A file problem falls
            # back to DEVNULL so it can never block the capture start.  The
            # parent's copy is closed right after Popen (the child holds its own).
            try:
                base = (os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
                        else os.path.dirname(os.path.abspath(__file__)))
                err = open(os.path.join(base, "_rt_capture_stderr.log"), "ab")
            except Exception:
                err = subprocess.DEVNULL
            try:
                self._proc = subprocess.Popen(
                    self.command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=err,
                    creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0)
                                   | getattr(subprocess, "HIGH_PRIORITY_CLASS", 0)))
            finally:
                if err is not subprocess.DEVNULL:
                    err.close()
            self._reader = threading.Thread(target=self._read, args=(self._proc,),
                                            name="rt_capture reader", daemon=True)
            self._reader.start()
        elif self._paused:
            self._send(b"R\n")
        else:
            return
        self._paused = False
        self._wait_ready()

    def reconfigure(self, callback, samplerate, blocksize, latency):
        """v158: reopen the device with the next mode's parameters and hand
        the blocks to its callback - the process stays, so a mode switch
        costs a device reopen (~0.02 s synthetic) instead of a new process
        (~1.0 s).  The callback is swapped by the reader thread at the
        "stream open" record, so blocks captured for the old mode never
        reach the new one.  Raises RuntimeError like start() if the device
        does not open; the caller then falls back to a new process."""
        self.samplerate = float(samplerate)
        self.blocksize = int(blocksize)
        self.latency = latency
        self._next_callback = callback
        self._ready.clear()
        self._send(f"C {self.samplerate!r} {self.blocksize} {self.latency}\n".encode())
        self._paused = False
        self._wait_ready()

    def _wait_ready(self):
        deadline = time.perf_counter() + READY_TIMEOUT_S
        while not self._ready.wait(0.1):
            if self._proc.poll() is not None or time.perf_counter() > deadline:
                rc = self._proc.poll()
                self.close()
                raise RuntimeError(f"rt_capture: the capture process did not open "
                                   f"device {self.device} (exit code {rc})")

    def stop(self):
        """Pause: the device is released, the process stays up."""
        if self._proc is None or self._paused:
            return
        self._ready.clear()
        self._send(b"P\n")
        self._paused = True

    def close(self):
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            proc.stdin.close()               # EOF -> the child closes and exits
        except OSError:
            pass
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    @property
    def active(self):
        return self._proc is not None and not self._paused

    @property
    def alive(self):
        """The process is up (paused or running) - reusable by reconfigure()."""
        return self._proc is not None and self._proc.poll() is None

    @property
    def pid(self):
        return self._proc.pid if self._proc is not None else None

    def _send(self, data):
        try:
            self._proc.stdin.write(data)
            self._proc.stdin.flush()
        except OSError:
            pass                             # gone; the reader reports EOF

    def _read(self, proc):
        import numpy as np
        rd, hdr = proc.stdout, HEADER
        while True:
            h = rd.read(hdr.size)
            if len(h) < hdr.size:
                break
            ts, flags, frames = hdr.unpack(h)
            if frames == 0:
                if self._next_callback is not None:
                    self._callback, self._next_callback = self._next_callback, None
                self._ready.set()
                continue
            raw = rd.read(frames * 4)
            if len(raw) < frames * 4:
                break
            block = np.frombuffer(raw, dtype=np.float32).reshape(-1, 1)
            status = sd.CallbackFlags(flags) if flags and sd is not None else None
            try:
                self._callback(block, frames, None, status, now=ts)
            except Exception:
                traceback.print_exc()
        if self._proc is proc and self._ready.is_set():   # died while live
            try:
                rc = proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                rc = None
            print(f"[rt_capture] capture process ended (exit code {rc}) - "
                  f"no more input audio until the mode is restarted", flush=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
