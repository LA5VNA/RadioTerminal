"""Attempt 18 (26.11.2026), development form: R18 = R12 / R15's front end (rtty_rx15.Rx15Stream: mixer, frequency
correction, tone filters, soft decision, gate) with a new framing step.

Framing as the most likely SEQUENCE of "line at rest" and "a character starts here" (dynamic programming), instead of
one start edge at a time with a timing memory:
  - v is the soft decision per sample (+ = mark). On a grid of S samples the line is either at rest for one step
    (score: the sum of v over the step / one bit) or a character starts: start bit, 5 data bits, `stop` stop bits
    (score: -start + sum |data| + stop x stop bit - prior, each bit the mean of v over its middle `integ` part).
  - the best path over a window of W steps ahead of the last decided point is found; its first character is decided
    when it starts within ADV steps (it then has at least `lag` characters of audio after it), otherwise ADV steps
    of rest are decided. The window then starts again from the decided point.
A character may start at any time after the one before, so rests between keystrokes and a clock difference between
sender and receiver are part of the model; its neighbours still hold it in place when its own start or stop bit is
damaged. Own code, nothing ported.
"""
import numpy as np

from rtty_rx15 import Rx15Stream, DEC, LTRS, FIGS, SPACE

S = 8                                                         # grid step, decimated samples (about 1/15 bit)


class Rx18Stream(Rx15Stream):
    def __init__(self, *a, stop=1.4, prior=0.0, lag=4.0, integ=0.75, both=0.25, fade=0.05, mid=0.25, dense=0.10, free=True, **kw):   # stop was 1.0 in an earlier stage
        super().__init__(*a, integ=integ, **kw)
        self.free = free                                      # 18c: False = 18b's fixed middle filter only (_mid_free)
        self.tol = 5.0                                        # 18c: Hz a tone's frames may differ (ID tones: 10.8 Hz apart)
        # The gate (measured on the bench): the power of the tone that is ON, sample by
        # sample, / the rest of the band over the window. The old measure (2 x the weaker tone) fell when the line
        # rested between keystrokes; it must still reach both x gate. fade: a character whose own on-power is below
        # fade x the window's mean (a deep fade, or noise next to the signal) is not shown.
        self.both, self.fade, self.pon, self.pbase = both, fade, np.zeros(0), 0
        # 18b: mid = the most power the window may hold BETWEEN the two tones, as a share of the on-power or of the
        # rest of the band, whichever is larger. RTTY leaves that part empty (0.03-0.05 of the on-power measured on
        # the bench); noise alone puts about 0.04 of the rest there; the ID tones (RSID) sent before a transmission
        # put 0.33-4.5 of the on-power and over 0.5 of the rest there. With the on-power alone a signal as weak as
        # the noise was cut (awgn 6 dB weaker: +67 errors on attempt 18's 15 audios). None = off.
        # Tried and dropped: on-power also in the start bit alone (against the one character the onset of a
        # transmission can give, begun in the silence before it): fading takes one tone at a time, watt_poor +118
        # errors on attempt 18's 75 weak audios (bench logs). On-power in each half of the character
        # instead: watt_poor +60 (bench logs), also dropped. That one character is left.
        self.mid, self.midv = mid, 0.0
        # 18b: dense = the least share of the window the band power must fill: (sum p)^2 / (w x sum p^2), 1 for an
        # even power, 0.5 for noise or for half a window of signal, the duty for a burst. A click in silence (the
        # sound card's stop click 1.3 s after a transmission) fills a few per cent and gave one character. None = off.
        self.dense, self.densev = dense, 0.0
        T = self.T
        self.stop, self.prior = stop, prior
        self.Lg = int(round((6 + stop) * T / S))              # a character's length on the grid
        self.ADV = self.Lg
        self.W = 2 * self.Lg + int(round(lag * 7.5 * T / S))
        self.need = int(np.ceil((6 + stop) * T)) + 2
        self.c = 0                                            # decided up to this grid index
        self.ctr = (np.arange(6) + 0.5) * T                   # middles of start + 5 data bits
        self.sc = (6 + 0.5 * stop) * T                        # middle of the stop bit(s)
        self.sh = max(1, int(round(self.hw * stop)))          # half width of the stop mean

    def flush(self):
        self.pend += self._frame(True)
        return self._show(True)

    def _mid_free(self, lo):
        """18c: the rescue when the fixed middle check fails. True when the window holds RTTY's fixed frequencies and
        not the ID tones' many: the audio BEFORE the correction is cut into frames (_lines), the frames with at least
        a quarter of the strongest frame's power are kept (at least 4 needed), and at least 80 % of them lie within
        tol Hz of one frequency (the other tone faded away) or of two frequencies one shift apart (+-2 x tol).
        Why it is needed: while the correction is still wrong (it holds a value found in noise for the first 1.5 s
        of a transmission, 40-50 Hz off) one RTTY tone leaks into the fixed middle filter.
        Tried and dropped: the least power of the middle filter moved within the correction's range (an ID tone at
        the edge always leaves an empty place: 6 characters outside the text came back on the bench); the same
        against the pair's power at that place (the tone filters are too wide to tell an ID tone from a pair); both
        tones required in narrow windows (fading takes one tone at a time: a "CQ" was lost again)."""
        seg = self.raw[max(lo, self.abase, 0) - self.abase:max(lo + self.w - self.abase, 0)]
        f, p = self._lines(seg)
        f = f[p >= 0.25 * p.max()] if len(p) else f
        if len(f) < 4:
            return False
        m = np.median(f)
        if np.mean(np.abs(f - m) <= self.tol) >= 0.8:         # one tone only (the other faded)
            return True
        cut = 0.5 * (f.min() + f.max())
        a, b = np.median(f[f < cut]), np.median(f[f >= cut])
        near = np.minimum(np.abs(f - a), np.abs(f - b)) <= self.tol
        return bool(near.mean() >= 0.8 and abs(b - a - 2 * self.half) <= 2 * self.tol)

    def _lines(self, seg):
        """The strongest frequency (Hz, before the correction) and its power in every frame of 512 samples, step 256
        (93 ms: one ID tone, 10.8 Hz per bin), within the tone pair's reach."""
        if len(seg) < 512:
            return np.zeros(0), np.zeros(0)
        fr = np.lib.stride_tricks.sliding_window_view(seg, 512)[::256] * np.hanning(512)
        df = self.fs2 / 512
        r = int((self.half + self.d[-1] + 15.0) / df)
        S = np.abs(np.fft.fft(fr, axis=1)) ** 2
        S = np.concatenate((S[:, -r - 1:], S[:, :r + 2]), axis=1)          # column r + 1 = 0 Hz
        i = 1 + np.argmax(S[:, 1:-1], axis=1)
        a, b, c = (S[np.arange(len(S)), i + q] for q in (-1, 0, 1))
        den = a - 2 * b + c
        return (i - r - 1 + 0.5 * (a - c) / np.where(den, den, 1.0)) * df, b

    def _show(self, everything):                             # Rx15Stream._show with the gate above
        out, end = [], self.abase + len(self.pw)
        while self.pend:
            code, q, e = self.pend[0]
            lo = int(e + 3.75 * self.T) - self.w // 2
            if lo + self.w > end and not everything:
                break
            del self.pend[0]
            win = self.pw[max(lo, self.abase, 0) - self.abase:max(lo + self.w - self.abase, 0)]
            pm, ps, pa, pc = win.sum(axis=0)
            on = self.pon[max(lo, self.pbase, 0) - self.pbase:max(lo + self.w - self.pbase, 0)].sum()
            rest = max(pa - pm - ps, 1e-3 * pa)
            live = pa / self.w > 1e-12                       # else digital silence (rounding only): no value
            self.quality = float(on / rest) if live else 0.0
            self.midv = float(pc / on) if on > 0 else 0.0
            self.open = (self.quality >= self.gate and q >= self.own
                         and live and 2.0 * min(pm, ps) / rest >= self.both * self.gate)
            self.densev = float(pa * pa / (self.w * max(float((win[:, 2] ** 2).sum()), 1e-300)))
            if self.open and self.mid is not None:
                self.open = pc <= self.mid * max(on, rest) or (self.free and self._mid_free(lo))
            if self.open and self.dense is not None:
                self.open = self.densev >= self.dense
            if self.open and self.fade:
                i = max(int(e) - self.pbase, 0)
                own = self.pon[i:i + int(7.4 * self.T)]
                self.open = len(own) > 0 and own.mean() >= self.fade * on / self.w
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
        first = self.pend[0][2] if self.pend else self.pos
        keep = int(first + 3.75 * self.T) - self.w // 2 - 2
        if keep > self.abase:
            self.raw = self.raw[keep - self.abase:]
            self.pw, self.abase = self.pw[keep - self.abase:], keep
        if keep > self.pbase:
            self.pon, self.pbase = self.pon[keep - self.pbase:], keep
        return "".join(out)

    def _frame(self, final=False):
        n = self.abase + len(self.pw) - self.pbase - len(self.pon)
        if n > 0:                                            # the new samples: v and pw end at the same index
            v, pw = self.v[len(self.v) - n:], self.pw[len(self.pw) - n:]
            self.pon = np.concatenate((self.pon, np.where(v > 0, pw[:, 0], pw[:, 1])))
        T, Lg, hw, out = self.T, self.Lg, max(self.hw, 1), []
        while True:
            c = self.c
            g1 = min((self.base + len(self.v) - 2 - S) // S, c + self.W)
            n = g1 - c
            if n < (Lg if final else self.W):
                break
            lo = c * S - 1
            cs = np.concatenate(([0.0], np.cumsum(self.v[lo - self.base:g1 * S + S + 2 - self.base])))
            g = (c + np.arange(n + 1)) * S - lo               # grid points as indices into cs
            idle = (np.diff(cs[g]) / T).tolist()
            t = g[:n - Lg + 1].astype(float)                  # the starts whose character ends inside the window
            a = np.rint(t[None, :] + self.ctr[:, None] - hw).astype(int)
            B = (cs[a + 2 * hw + 1] - cs[a]) / (2 * hw + 1)   # 6 x starts: start bit, data bits
            a = np.rint(t + self.sc - self.sh).astype(int)
            Bs = (cs[a + 2 * self.sh + 1] - cs[a]) / (2 * self.sh + 1)
            chr_ = (-B[0] + np.abs(B[1:]).sum(axis=0) + self.stop * Bs - self.prior).tolist()
            F, bp = [0.0] * (n + 1), [False] * (n + 1)
            for i in range(1, n + 1):
                x = F[i - 1] + idle[i - 1]
                if i >= Lg:
                    y = F[i - Lg] + chr_[i - Lg]
                    if y > x:
                        x, bp[i] = y, True
                F[i] = x
            i, first = n, None
            while i > 0:
                if bp[i]:
                    i -= Lg
                    first = i
                else:
                    i -= 1
            if first is not None and (final or first <= self.ADV):
                p = np.append(B[:, first], Bs[first])
                out.append((int(sum(1 << k for k in range(5) if p[k + 1] > 0)), float(np.mean(np.abs(p))), float((c + first) * S)))
                self.c = c + first + Lg
            elif final:
                break
            else:
                self.c = c + self.ADV
        self.pos = float(self.c * S)
        keep = self.c * S - 3
        if keep > self.base:
            self.v, self.base = self.v[keep - self.base:], keep
        return out
