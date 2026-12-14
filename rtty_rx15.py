"""Plain-RTTY receiver front end and start-stop framing (attempt 12, 25.11.2026; in the project since 28.11.2026 as the front end of rtty_rx18.py).

Streaming version of attempt 11's receiver with the gate the sieve of attempt 12 chose (pw10x0.16+q30):
  1. the audio is mixed to 0 Hz at the centre frequency, low-pass filtered and decimated by 8;
  2. frequency correction: the power spectrum in blocks of 1024 samples (step 512) is summed over the last 2 s; the
     offset d (-35..+35 Hz) with the largest product of the power around d + shift/2 and around d - shift/2 is the
     signal's offset. It is used only when the pair is clear (product >= 5 x the noise floor's, the weaker tone
     >= 10 % of the stronger, not at the edge of the range); otherwise the last value is held. The audio is turned
     back by the offset;
  3. one narrow low-pass per tone (raised cosine in frequency, zero from 2 x the baud rate) gives the two tone
     magnitudes m and s; the soft decision per sample is (m - s) / (m + s), > 0 = mark;
  4. a character starts at a mark-to-space edge, with the start bit negative and the stop bit positive at their
     middles; the five data bits are read at their middles;
  5. timing memory: the next start is expected 7.5 bits after the last one; an edge within 0.3 bit is averaged with
     the expected place, and with no edge the expected place is used while the frame is valid there;
  6. a space puts the receiver back in letters (unshift on space);
  7. gate: "is an RTTY signal there", not "are the characters clean". Over `window_s` centred on the character:
     2 x the power of the weaker tone filter / the power of the rest of the band (+-1000 Hz minus the two tone
     filters). White noise gives a fixed small number, a weak signal lifts it, a lone carrier gives about 0.
     A character is shown when that is at least `gate` and its own eye opening is at least `own`. The text is
     therefore shown window_s / 2 later. (Attempt 11's gate, the mean |decision|, held back weak signals.)

Own code written for RadioTerminal by LA5VNA's project; the methods are textbook start-stop RTTY reception. Nothing
here is ported, and the module imports no other project module and does no file or network access.
"""
from collections import deque

import numpy as np
from scipy.ndimage import maximum_filter1d, minimum_filter1d
from scipy.signal import firwin, lfilter

# Attempt 15 (26.11.2026): one switch per theory in the bench logs; every default = attempt 12's receiver (R12).
#   width   H1  tone filter zero from width x baud (R12: 2.0)
#   atc     H2  decision with each tone weighed against its own running peak and the noise floor (R12: off)
#   own, keep_shift  H3  the character's own eye; True = a held-back character does not reset the shift
#   pull, coast      H4  share of the way the expected start moves towards the edge (R12: 0.5); frames read at the
#                        expected place although start / stop bit fail, at most `coast` in a row (R12: 0)
#   afc, afc_s, clear  H5  frequency correction on / its summing time / how clear the tone pair must be (R12: 2 s, 5)
#   integ   H6  the bit is the mean of the decision over integ x one bit around its middle (R12: 0 = one sample)

DEC = 8
LTRS, FIGS, SPACE = 0x1F, 0x1B, 0x04
NB, HOP, NFFT = 1024, 512, 4096


def tone_filter(fs2, baud, width=2.0):
    """Low-pass taps (sum 1): raised cosine in frequency, zero from width x baud."""
    b = width * baud
    n = 8192
    f = np.abs(np.fft.fftfreq(n, 1.0 / fs2))
    h = np.fft.fftshift(np.fft.ifft(np.where(f < b, 0.5 * (1.0 + np.cos(np.pi * f / b)), 0.0)).real)
    half = int(round(3.0 * fs2 / b))
    h = h[n // 2 - half:n // 2 + half + 1]
    return h / h.sum()


def _run(fn, x, tail, w):
    """Running max / min over the last w samples (causal), streaming: -> (values for x, the new tail of w - 1)."""
    y = np.concatenate((tail, x))
    c = fn(y, size=w, mode="nearest")                         # c[i] covers y[i - w // 2 .. i + w - w // 2 - 1]
    return c[np.arange(len(tail), len(y)) - (w - 1 - w // 2)], y[len(y) - (w - 1):]


class Rx15Stream:
    """feed(audio block) -> the newly shown text; flush() -> the text still waiting for its window.
    Attributes: open (the last character was shown), quality (its gate measure, 0 and up), offset (Hz, the frequency
    correction in use), chars (every judged character as (code, eye, start in input samples incl. the filter
    delay, shown))."""

    def __init__(self, fs, centre, inv_ltrs, inv_figs, shift=170.0, baud=45.45, gate=0.16, own=0.30,
                 afc_s=2.0, window_s=1.0, width=2.0, atc=False, keep_shift=False, pull=0.5, coast=0, afc=True,
                 clear=5.0, integ=0.0, idle=False):
        self.fs, self.centre, self.gate, self.own, self.idle = float(fs), float(centre), gate, own, idle
        self.atc, self.keep_shift, self.pull, self.coast, self.afc, self.clear = atc, keep_shift, pull, coast, afc, clear
        self.ncoast = 0
        self.inv = (inv_ltrs, inv_figs)
        fs2 = self.fs2 = self.fs / DEC
        self.T = fs2 / baud
        self.q = int(round(0.25 * self.T))
        self.h1 = firwin(95, 1000.0, fs=self.fs)
        self.skip = len(self.h1) // 2 // DEC                  # the filter delay in decimated samples
        h = tone_filter(fs2, baud, width)
        self.hw = int(round(0.5 * integ * self.T))            # H6: half width of the bit mean, samples
        self.w_pk, self.w_fl = int(16 * self.T), int(48 * self.T)   # H2: peak over 16 bits, floor over 48 bits
        self.tl = [np.zeros(w - 1) for w in (self.w_pk, self.w_pk, self.w_fl, self.w_fl)]   # mark / space peak, mark / space floor
        k = np.arange(len(h))
        self.ht = [h * np.exp(2j * np.pi * df * k / fs2) for df in (shift / 2, -shift / 2)]
        self.z1 = np.zeros(len(self.h1) - 1, complex)
        self.zt = [np.zeros(len(h) - 1, complex) for _ in self.ht]
        self.hc, self.zc = h, np.zeros(len(h) - 1, complex)   # 18b: the same filter between the two tones
        self.mid = (np.arange(7) + 0.5) * self.T              # start, 5 data bits, stop
        self.mid[6] = 6.6 * self.T
        self.n_in = 0                                         # input samples seen
        # frequency correction
        f = (np.arange(NFFT) - NFFT // 2) * fs2 / NFFT
        self.band = np.abs(f) <= 1000.0
        fb = f[self.band]
        self.wide = np.abs(fb) <= 800.0
        u = np.arange(-45.0, 45.01, fs2 / NFFT)
        self.g = np.exp(-u ** 2 / (2 * 15.0 ** 2))            # the width of one tone's main lobe
        self.d = np.arange(-35.0, 35.01, 0.5)
        self.ix = []
        for freq in (self.d + shift / 2, self.d - shift / 2):
            x = (freq - fb[0]) / (fb[1] - fb[0])
            i = np.floor(x).astype(int)
            self.ix.append((i, x - i))
        self.win = np.hanning(NB)
        self.spec = deque(maxlen=max(1, int(round(afc_s * fs2 / HOP))))
        self.hist = np.zeros(0, complex)                      # the last NB samples before the correction
        self.nz, self.nb = 0, 0                               # decimated samples seen, blocks done
        self.offset, self.ph = 0.0, 0.0
        # framing and gate
        self.v = np.zeros(1)                                  # soft decision; v[0] has the absolute index base
        self.base = -1
        self.pw = np.zeros((0, 4))                            # |mark|^2, |space|^2, |band|^2, |middle|^2 (18b); row 0 = index abase
        self.abase = 0
        self.yd = np.zeros((len(h) - 1) // 2, complex)        # the band samples delayed like the tone filters
        self.rd, self.raw = self.yd.copy(), np.zeros(0, complex)   # 18c: the same before the correction; raw[0] = index abase
        self.bw, self.half = width * baud, shift / 2          # the tone filters' zero and the tones' distance from the middle, Hz
        self.w = int(window_s * fs2)
        self.pos, self.pred = float(self.q), None
        self.pend = []
        self.quality, self.open, self.figs = 0.0, False, False
        self.chars = []
        self.shown = []                                       # start (input samples, as chars) of every character feed() returned

    def _estimate(self):
        """One more block of the spectrum; a new offset when the tone pair is clear."""
        blk = self.hist[-NB:] * self.win
        self.spec.append(np.abs(np.fft.fftshift(np.fft.fft(blk, NFFT))[self.band]) ** 2)
        C = np.convolve(np.sum(self.spec, axis=0), self.g, "same")
        floor = np.median(C[self.wide])
        cm, cz = (C[i] * (1 - w) + C[i + 1] * w for i, w in self.ix)
        sc = cm * cz
        j = int(np.argmax(sc))
        if (self.afc and 0 < j < len(self.d) - 1 and sc[j] >= self.clear * floor ** 2
                and min(cm[j], cz[j]) >= 0.1 * max(cm[j], cz[j])):
            a, b, c = sc[j - 1], sc[j], sc[j + 1]
            den = a - 2 * b + c
            self.offset = float(self.d[j] + 0.25 * (a - c) / (den if den else 1.0))

    def _correct(self, z):
        """The decimated samples turned back by the offset; the offset changes only where a block is complete."""
        out = []
        while len(z):
            n = min(len(z), NB + HOP * self.nb - self.nz)
            part, z = z[:n], z[n:]
            self.hist = np.concatenate((self.hist, part))[-NB:]
            ph = self.ph + 2 * np.pi * self.offset / self.fs2 * np.arange(1, n + 1)
            out.append(part * np.exp(-1j * ph))
            self.ph = float(ph[-1] % (2 * np.pi)) if n else self.ph
            self.nz += n
            if self.nz == NB + HOP * self.nb:
                self._estimate()
                self.nb += 1
        return np.concatenate(out) if out else np.zeros(0, complex)

    def feed(self, x):
        x = np.asarray(x, dtype=np.float64).ravel()
        z = x * np.exp(-2j * np.pi * self.centre * (self.n_in + np.arange(len(x))) / self.fs)
        y, self.z1 = lfilter(self.h1, 1.0, z, zi=self.z1)
        y = y[(-self.n_in) % DEC::DEC]                        # the samples whose input index is a multiple of 8
        self.n_in += len(x)
        if self.skip:                                         # drop the filter delay once
            n = min(self.skip, len(y))
            y, self.skip = y[n:], self.skip - n
        rd = np.concatenate((self.rd, y))                     # 18c: before the frequency correction, delayed like yd
        self.raw, self.rd = np.concatenate((self.raw, rd[:len(y)])), rd[len(y):]
        y = self._correct(y)
        yd = np.concatenate((self.yd, y))
        yd, self.yd = yd[:len(y)], yd[len(y):]
        mag = []
        for i in (0, 1):
            t, self.zt[i] = lfilter(self.ht[i], 1.0, y, zi=self.zt[i])
            mag.append(np.abs(t))
        if self.atc:
            # Non-coherent FSK with unequal, known tone amplitudes (large-signal form of the likelihood rule):
            # A_m * m - A_s * s - (A_m^2 - A_s^2) / 2, every magnitude counted from the noise floor and clipped at its peak.
            am, self.tl[0] = _run(maximum_filter1d, mag[0], self.tl[0], self.w_pk)
            az, self.tl[1] = _run(maximum_filter1d, mag[1], self.tl[1], self.w_pk)
            fm, self.tl[2] = _run(minimum_filter1d, mag[0], self.tl[2], self.w_fl)
            fz, self.tl[3] = _run(minimum_filter1d, mag[1], self.tl[3], self.w_fl)
            fl = np.minimum(fm, fz)
            am, az = am - fl, az - fl
            m, s = np.minimum(mag[0] - fl, am), np.minimum(mag[1] - fl, az)
            v = (am * m - az * s - 0.5 * (am ** 2 - az ** 2)) / (0.5 * (am ** 2 + az ** 2) + 1e-12)
        else:
            v = (mag[0] - mag[1]) / (mag[0] + mag[1] + 1e-12)
        self.v = np.concatenate((self.v, v))
        c, self.zc = lfilter(self.hc, 1.0, y, zi=self.zc)
        self.pw = np.concatenate((self.pw, np.column_stack((mag[0] ** 2, mag[1] ** 2, np.abs(yd) ** 2, np.abs(c) ** 2))))
        self.pend += self._frame()
        return self._show(False)

    def flush(self):
        return self._show(True)

    def _show(self, everything):
        """Judge the waiting characters whose window is complete (all of them at flush: the rest counts as 0)."""
        out, end = [], self.abase + len(self.pw)
        while self.pend:
            code, q, e = self.pend[0]
            lo = int(e + 3.75 * self.T) - self.w // 2
            if lo + self.w > end and not everything:
                break
            del self.pend[0]
            pm, ps, pa = self.pw[max(lo, self.abase, 0) - self.abase:max(lo + self.w - self.abase, 0)].sum(axis=0)[:3]
            # pa / w <= 1e-12 = digital silence (rounding only): no value
            self.quality = float(2.0 * min(pm, ps) / max(pa - pm - ps, 1e-3 * pa)) if pa / self.w > 1e-12 else 0.0
            self.open = self.quality >= self.gate and q >= self.own
            self.chars.append((code, q, e * DEC, self.open))
            if not self.open:
                self.figs = self.figs and self.keep_shift
            elif code == LTRS:
                self.figs = False
            elif code == FIGS:
                self.figs = True
            elif code:
                out.append(self.inv[self.figs].get(code, "?"))
                self.shown += [e * DEC] * len(out[-1])
                if code == SPACE:
                    self.figs = False
        first = self.pend[0][2] if self.pend else self.pos     # no later character starts before this
        keep = int(first + 3.75 * self.T) - self.w // 2 - 2
        if keep > self.abase:
            self.raw = self.raw[keep - self.abase:]
            self.pw, self.abase = self.pw[keep - self.abase:], keep
        return "".join(out)

    def _edges(self, a, b):
        """absolute indices i in [a, b) with v[i - 1] > 0 >= v[i] (mark to space)."""
        a = max(a, self.base + 1)
        if b <= a:
            return np.zeros(0, int)
        w = self.v[a - 1 - self.base:b - self.base]
        return np.flatnonzero((w[:-1] > 0) & (w[1:] <= 0)) + a

    def _at(self, e):
        i = np.rint(e + self.mid).astype(int) - self.base
        if not self.hw:
            return self.v[i]
        return np.array([self.v[max(k - self.hw, 0):k + self.hw + 1].mean() for k in i])

    def _frame(self):
        T, out = self.T, []
        last = self.base + len(self.v) - int(7.5 * T) - self.q - 2      # a frame must lie wholly in the buffer
        while True:
            e = p = None
            if self.pred is not None:
                if self.pred >= last:
                    break                                               # wait for more audio
                c = self._edges(int(np.ceil(self.pred - 0.3 * T)), int(self.pred + 0.3 * T) + 1)[:4]
                e = self.pred + self.pull * (c[np.argmin(np.abs(c - self.pred))] - self.pred) if len(c) else self.pred
                p = self._at(e)
                if p[0] < 0 < p[6]:
                    self.ncoast = 0
                elif self.ncoast < self.coast and not (self.idle and self._at(self.pred).min() > 0):
                    self.ncoast += 1                                    # H4: keep the rhythm through a bad start / stop bit
                    e = self.pred                                       # (idle: but a line resting on mark is no character)
                    p = self._at(e)
                else:
                    e = None
                self.pred = None
            if e is None:
                for c in self._edges(int(np.ceil(self.pos)), last):
                    p = self._at(float(c))
                    if p[0] < 0 < p[6]:
                        e = float(c)
                        self.ncoast = 0
                        break
                if e is None:
                    self.pos = float(max(last, int(np.ceil(self.pos))))
                    break
            out.append((int(sum(1 << k for k in range(5) if p[k + 1] > 0)), float(np.mean(np.abs(p))), e))
            self.pos, self.pred = e + 6.9 * T, e + 7.5 * T
        keep = int(min(self.pos, self.pred if self.pred is not None else self.pos) - 0.3 * T) - 2
        if keep > self.base:
            self.v, self.base = self.v[keep - self.base:], keep
        return out
