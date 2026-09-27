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

"""
Shared TX player (extracted from radioterminal.py, v53).

ONE place that turns a rendered TX buffer into sound at the live master TX level.
Every mode's transmit audio flows through here, so the TX-level slider regulates
amplitude in REAL TIME during the whole transmission and Abort stops within one chunk.

The module is deliberately app-agnostic: instead of reaching into the GUI it takes the
small pieces of live state it needs as callables, wired once by radioterminal.py:
  - scale_getter() -> float : the master TX scale (config tx_output_scale), read LIVE
  - abort_getter() -> bool  : True when the operator pressed Abort, polled per chunk
  - dbg(msg)                : debug-log line (may be a no-op)
  - report_peak(pk)         : feed the TX meter its latest peak
  - wav_record(audio)       : tap the played buffer into the WAV recorder
  - stream_fn(audio, sr, device) : the streaming primitive play_tx_audio calls (the app
        wires this to its own _stream_play_audio so it stays mockable in tests)

There is no raw sd.play() here: streaming uses one continuous sd.OutputStream so there
is no inter-chunk gap and no single-call truncation ceiling. (sd.play remains only for
the short level test tone, in radioterminal.py.)
"""

import numpy as np
import sounddevice as sd


def stream_play_audio(audio, samplerate, device, *, scale_getter, abort_getter, dbg=None,
                      report_peak=None):
    """Play arbitrarily long audio via sd.OutputStream with chunked writes to a single
    continuous stream.

    sd.play() truncates at ~175 s on some Windows/PortAudio backends, and sequential
    sd.play() calls leave inter-chunk gaps that destroy symbol-stream alignment. This:
      - uses ONE sd.OutputStream (no single-call ceiling),
      - writes 200 ms chunks via stream.write() (blocks until ring-buffer room, so no
        gap between chunks because the stream is never closed/reopened),
      - reads the master scale LIVE per chunk with a short anti-click ramp (the single
        place the TX level is applied; polarity is already applied upstream),
      - polls abort_getter() per chunk, and waits 1.5 s after the last write to drain.

    stream.write() reports whether PortAudio ran out of data before this call, and that
    report used to be thrown away.  A nine-minute VGR4FSK transmission was measured to
    lose exactly one 0.2 s chunk 400 s in, displacing every symbol after it, and the
    transmit side had no way to say it had stumbled.  Now it does, with the position in
    the buffer so it can be lined up against the receiving station's break.

    AUDIO START / AUDIO END are the two lines that say when sound is actually on the
    cable.  The caller's STREAM PLAY is logged before the channel fade is computed
    (measured over 121 transmissions: 2.16 s minimum, 4.36 s median, 67 s maximum
    ahead of the first sample) and STREAM DONE after the deliberate 1.5 s drain, so
    neither marks the audio itself - a mistake that has already produced one wrong
    overlap analysis.  AUDIO START is written when the first chunk goes to PortAudio
    (playback begins within the output latency of it), AUDIO END when the last chunk
    has been handed over (playback ends one ring buffer later, bounded by the same
    latency, which the START line reports).
    """
    audio_1d = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
    chunk_n = max(1, int(round(samplerate * 0.2)))
    stream = sd.OutputStream(samplerate=samplerate,
                             channels=1,
                             dtype='float32',
                             device=device)
    stream.start()
    prev_scale = float(scale_getter())
    underflows = 0
    try:
        n = len(audio_1d)
        i = 0
        if dbg:
            # The test stubs have no .latency; a real sd.OutputStream reports a float.
            lat = getattr(stream, "latency", None)
            dbg("_stream_play_audio: AUDIO START (%.1f s to play, output latency %s)"
                % (n / samplerate,
                   ("%.0f ms" % (lat * 1000)) if isinstance(lat, (int, float))
                   else "unknown"))
        while i < n:
            if abort_getter():
                if dbg:
                    dbg("_stream_play_audio: ABORT requested, stopping")
                break
            chunk = audio_1d[i:i + chunk_n].astype(np.float32, copy=True)
            cur_scale = float(scale_getter())
            if chunk.size:
                ramp = np.linspace(prev_scale, cur_scale, num=chunk.size, dtype=np.float32)
                chunk *= ramp
                if report_peak is not None:
                    # Feed the GUI "Peak out" meter per 200 ms chunk, post-scale, so it
                    # follows the whole transmission (one value per TX let it die in ~3 s).
                    report_peak(float(np.max(np.abs(chunk))))
            prev_scale = cur_scale
            underflowed = stream.write(chunk.reshape(-1, 1))
            if underflowed:
                underflows += 1
                if dbg and (underflows <= 5 or underflows % 20 == 0):
                    dbg("_stream_play_audio: OUTPUT UNDERFLOW #%d at %.1f s of %.1f s "
                        "- AUDIO WAS LOST ON TRANSMIT"
                        % (underflows, i / samplerate, n / samplerate))
            i += chunk_n
        if dbg:
            # min(i, n): on abort the loop breaks before writing the chunk at i.
            dbg("_stream_play_audio: AUDIO END (wrote %.1f of %.1f s; playback "
                "ends within the output latency)" % (min(i, n) / samplerate,
                                                     n / samplerate))
        if underflows and dbg:
            dbg("_stream_play_audio: %d output underflow(s) in this transmission"
                % underflows)
        sd.sleep(1500)
    finally:
        stream.stop()
        stream.close()


def play_tx_audio(rsid_audio, data_audio, samplerate, device, label="TX", *,
                  scale_getter, dbg, report_peak, wav_record, stream_fn):
    """Play optional RSID + data audio as one continuous, live-scaled buffer.

    RSID (if present) and the data are concatenated and streamed with no inter-segment
    gap and a single drain. The master TX scale is applied LIVE, per audio chunk, inside
    the streaming primitive (stream_fn -> stream_play_audio) - so the buffer is NOT
    pre-scaled here; this routine only meters the peak, records the WAV tap, and streams.
    Polarity is already applied by the per-mode send code, so neither scale nor polarity
    is double-applied.
    """
    # Peak for the TX meter (scaled), using the live master scale.
    try:
        scale = float(scale_getter())
        pk = (float(np.max(np.abs(data_audio))) * scale) if getattr(data_audio, "size", 0) else 0.0
        report_peak(pk)
    except Exception:
        pass

    if rsid_audio is not None:
        play_audio = np.concatenate([rsid_audio, data_audio])
    else:
        play_audio = data_audio
    total_s = len(play_audio) / samplerate
    if dbg:
        dbg(f"{label}: STREAM PLAY ({total_s:.1f}s, live-scaled) dev={device}")
    wav_record(play_audio)
    stream_fn(play_audio, samplerate, device)
    if dbg:
        dbg(f"{label}: STREAM DONE")
