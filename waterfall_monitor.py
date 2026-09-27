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

import sys
import argparse
import os
import datetime
import traceback
import numpy as np
import sounddevice as sd
from PyQt5.QtWidgets import (QApplication, QMainWindow, QVBoxLayout, QHBoxLayout, 
                             QWidget, QLabel, QProgressBar, QSlider)
from PyQt5.QtCore import Qt, QTimer, QRectF, QSettings
import pyqtgraph as pg

# Version - bump on changes and update the date
APP_VERSION = 2
APP_VERSION_DATE = "24.09.2026"

# --- CONFIG ---
# Folder shared with radioterminal.py: the exe folder when frozen, else this script's folder
if getattr(sys, 'frozen', False):
    BASE_DIR = os.path.dirname(sys.executable) if hasattr(sys, '_MEIPASS') else os.path.dirname(os.path.abspath(sys.executable))
    # A config.py in the exe folder wins over the bundled one
    external_config_path = os.path.join(BASE_DIR, "config.py")
    if os.path.exists(external_config_path):
        if BASE_DIR not in sys.path:
            sys.path.insert(0, BASE_DIR)
        print(f"[DEBUG] Loading external config.py from: {external_config_path}")
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

try:
    import config
    SAMPLE_RATE = config.SAMPLE_RATE
except ImportError:
    # Fall back to the default value
    SAMPLE_RATE = 48000

class WaterfallWindow(QMainWindow):
    def __init__(self, device_id, device_name="Unknown", dock_geometry=None, dock_mode="docked"):
        super().__init__()
        self.setWindowTitle(
            f"Monitor HD  -  Version: {APP_VERSION}, {APP_VERSION_DATE}  -  {device_name} (ID: {device_id})"
        )
        self.dock_geometry = dock_geometry
        self.dock_mode = dock_mode
        
        # Default size (when no saved position exists)
        self.resize(1100, 700)

        # Settings object (stored in the Windows registry)
        self.settings = QSettings("RadioProsjekt", "Olivia_Monitor")

        # Main layout
        main_widget = QWidget()
        self.setCentralWidget(main_widget)
        main_layout = QHBoxLayout() 
        main_widget.setLayout(main_layout)

        # ==========================================
        # LEFT PANEL (controls)
        # ==========================================
        side_layout = QVBoxLayout()
        main_layout.addLayout(side_layout, stretch=1)

        # 1. VU Meter
        self.vu_bar = QProgressBar()
        self.vu_bar.setOrientation(Qt.Vertical)
        self.vu_bar.setRange(0, 100)
        self.vu_bar.setValue(0)
        self.vu_bar.setTextVisible(False)
        side_layout.addWidget(QLabel("Input Level"))
        side_layout.addWidget(self.vu_bar, stretch=3)

        # 2. Gain Slider
        side_layout.addWidget(QLabel("Gain (Brightness)"))
        self.gain_slider = QSlider(Qt.Vertical)
        self.gain_slider.setRange(0, 400) 
        self.gain_slider.setValue(200) # Default value
        side_layout.addWidget(self.gain_slider, stretch=2)

        # 3. Contrast Slider
        side_layout.addWidget(QLabel("Contrast"))
        self.contrast_slider = QSlider(Qt.Vertical)
        self.contrast_slider.setRange(1, 100) 
        self.contrast_slider.setValue(20) # Default value
        side_layout.addWidget(self.contrast_slider, stretch=2)

        # ==========================================
        # RIGHT PANEL (plots)
        # ==========================================
        graph_layout = QVBoxLayout()
        main_layout.addLayout(graph_layout, stretch=4)
        
        self.fs = SAMPLE_RATE
        
        # Waterfall settings (read from config.py)
        self.chunk_size = config.WATERFALL_CHUNK_SIZE
        self.fft_size = config.WATERFALL_FFT_SIZE
        
        self.history_len = config.WATERFALL_HISTORY_LEN
        self.f_min = config.WATERFALL_F_MIN
        self.f_max = config.WATERFALL_F_MAX
        
        # FFT axes
        freqs = np.fft.rfftfreq(self.fft_size, 1.0/self.fs)
        self.idx_min = np.argmax(freqs >= self.f_min)
        self.idx_max = np.argmax(freqs >= self.f_max)
        self.freq_axis = freqs[self.idx_min:self.idx_max]

        # --- Plot 1: spectrum ---
        self.plot_widget = pg.PlotWidget(title="Signal strength (dB)")
        self.plot_widget.showGrid(x=True, y=True, alpha=0.3)
        self.plot_widget.setXRange(self.f_min, self.f_max)
        self.plot_widget.setYRange(0, 255)
        # Disable pan/zoom
        self.plot_widget.setMouseEnabled(x=False, y=False)
        self.plot_widget.setMenuEnabled(False)
        self.curve = self.plot_widget.plot(pen=pg.mkPen('y', width=2))
        
        # MARKERS (based on the Olivia configuration in config.py)
        # Bandwidth: (NUM_TONES - 1) / 2 * TONE_SPACING
        self.center_freq = config.CENTER_FREQ
        self.offset_hz = ((config.NUM_TONES - 1) / 2.0) * config.TONE_SPACING
        self.side_freqs = [self.center_freq - self.offset_hz, self.center_freq + self.offset_hz]

        center_pen = pg.mkPen(color=(200, 200, 200, 150), width=1, style=Qt.DashLine)
        side_pen = pg.mkPen(color=(0, 255, 0, 200), width=1, style=Qt.DashLine)

        # Centre line (faint, NOT draggable - set by a click)
        self.center_line_spectrum = pg.InfiniteLine(pos=self.center_freq, angle=90, movable=False, pen=center_pen)
        self.plot_widget.addItem(self.center_line_spectrum)
        
        # Edge lines (green, slightly stronger, NOT movable)
        self.side_lines_spectrum = []
        for f in self.side_freqs:
            line = pg.InfiniteLine(pos=f, angle=90, movable=False, pen=side_pen)
            self.side_lines_spectrum.append(line)
            self.plot_widget.addItem(line)

        graph_layout.addWidget(self.plot_widget, stretch=1)

        # --- Plot 2: waterfall ---
        self.img_widget = pg.PlotWidget(title="Waterfall (history)")
        self.img_widget.setLabel('bottom', 'Frequency', units='Hz')
        self.img_widget.setXRange(self.f_min, self.f_max)
        self.img_widget.setYRange(0, self.history_len)
        # Disable pan/zoom and all interactive features
        self.img_widget.setMouseEnabled(x=False, y=False)
        self.img_widget.setMenuEnabled(False)
        # Disable annotations and the other interactive features
        self.img_widget.hideButtons()
        
        self.img_item = pg.ImageItem()
        self.img_widget.addItem(self.img_item)

        # Waterfall MARKER (same lines as in the spectrum, NOT movable)
        self.center_line_waterfall = pg.InfiniteLine(pos=self.center_freq, angle=90, movable=False, pen=center_pen)
        self.img_widget.addItem(self.center_line_waterfall)
        
        self.side_lines_waterfall = []
        for f in self.side_freqs:
            line = pg.InfiniteLine(pos=f, angle=90, movable=False, pen=side_pen)
            self.side_lines_waterfall.append(line)
            self.img_widget.addItem(line)

        # Colour map
        pos = np.array([0.0, 0.2, 0.5, 0.8, 1.0])
        color = np.array([
            [0, 0, 0, 255],       # Black
            [0, 0, 150, 255],     # Blue
            [200, 0, 200, 255],   # Purple
            [255, 150, 0, 255],   # Orange
            [255, 255, 255, 255]  # White
        ], dtype=np.ubyte)
        color_map = pg.ColorMap(pos, color)
        self.img_item.setLookupTable(color_map.getLookupTable(0.0, 1.0, 256))
        
        graph_layout.addWidget(self.img_widget, stretch=2)
        
        # A left click in either plot moves the centre line there
        def make_click_handler(widget, name):
            def on_click(event):
                if event.button() == Qt.LeftButton:
                    try:
                        vb = widget.getViewBox()
                        # Try the different ways of getting the position
                        if hasattr(event, 'scenePos'):
                            view_pos = vb.mapSceneToView(event.scenePos())
                        elif hasattr(event, 'pos'):
                            view_pos = vb.mapToView(event.pos())
                        else:
                            return
                        # Clamp to the valid range
                        freq = max(self.f_min, min(self.f_max, view_pos.x()))
                        print(f"[DEBUG] Click in {name}: {freq:.2f} Hz")
                        self.set_center_freq(freq)
                    except Exception as e:
                        print(f"[ERROR] Could not handle {name} click: {e}")
                        traceback.print_exc()
            return on_click

        self.plot_widget.scene().sigMouseClicked.connect(make_click_handler(self.plot_widget, "spectrum"))
        self.img_widget.scene().sigMouseClicked.connect(make_click_handler(self.img_widget, "waterfall"))

        # Disable every shortcut that could trigger an annotation
        # Stops a right-click or a shortcut from activating annotations
        self.plot_widget.setContextMenuPolicy(Qt.NoContextMenu)
        self.img_widget.setContextMenuPolicy(Qt.NoContextMenu)

        # Ring Buffer
        self.audio_buffer = np.zeros(self.fft_size)
        self.fft_window = np.blackman(self.fft_size)
        self.waterfall_data = np.zeros((len(self.freq_axis), self.history_len))
        self.latest_chunk = None
        
        # Files for the exchange with radioterminal.py
        self.freq_file = os.path.join(BASE_DIR, ".waterfall_freq.txt")
        self.offset_file = os.path.join(BASE_DIR, ".waterfall_offset.txt")
        self._last_offset_hz = self.offset_hz
        self._last_file_center = self.center_freq
        
        # Write the initial frequency to the file
        self.write_freq_to_file()

        # --- LOAD SAVED SETTINGS ---
        self._wf_log(f"Starting: mode={self.dock_mode} device={device_name}(ID:{device_id}) "
                      f"dock_geometry={self.dock_geometry} frozen={getattr(sys, 'frozen', False)}")
        self.load_settings()

        # Start audio
        try:
            self.stream = sd.InputStream(
                device=device_id,
                channels=1,
                samplerate=self.fs,
                blocksize=self.chunk_size,
                callback=self.audio_callback
            )
            self.stream.start()
            self._wf_log(f"Audio stream started: {device_name} (ID: {device_id}) sr={self.fs}")
        except Exception as e:
            print(f"[ERROR] {e}")
            sys.exit(1)

        self.timer = QTimer()
        self.timer.timeout.connect(self.update_plot)
        self.timer.start(config.WATERFALL_UPDATE_MS)

    def _wf_log(self, msg):
        """Structured waterfall log with timestamp."""
        try:
            ts = datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]
            print(f"[WF {ts}] {msg}", flush=True)
        except Exception:
            pass

    def _validate_geometry_on_screen(self):
        """Ensure the window is visible on at least one active screen."""
        try:
            from PyQt5.QtWidgets import QDesktopWidget
            desktop = QDesktopWidget()
            geo = self.geometry()
            wx, wy = geo.x(), geo.y()
            for i in range(desktop.screenCount()):
                screen_rect = desktop.screenGeometry(i)
                if screen_rect.contains(wx + 50, wy + 50):
                    self._wf_log(f"Window visible on screen {i}: {screen_rect.x()},{screen_rect.y()} {screen_rect.width()}x{screen_rect.height()}")
                    return
            primary = desktop.screenGeometry(desktop.primaryScreen())
            self._wf_log(f"Window at {wx},{wy} not visible on any screen, moving to primary: {primary.x()},{primary.y()}")
            self.move(primary.x() + 50, primary.y() + 50)
        except Exception as e:
            self._wf_log(f"Geometry validation error: {e}")

    def load_settings(self):
        # 1. Restore the window position and size
        if self.dock_mode == "docked" and self.dock_geometry is not None:
            x, y, w, h = self.dock_geometry
            self.setGeometry(x, y, w, h)
            self._wf_log(f"Docked mode: geometry set to {x},{y} {w}x{h}")
        elif self.dock_mode == "floating":
            geometry = self.settings.value("geometry")
            if geometry:
                self.restoreGeometry(geometry)
                self._wf_log("Floating mode: restored saved geometry")
            elif self.dock_geometry is not None:
                x, y, w, h = self.dock_geometry
                self.setGeometry(x, y, w, h)
                self._wf_log(f"Floating mode: no saved geometry, using dock position {x},{y} {w}x{h}")
        else:
            geometry = self.settings.value("geometry")
            if geometry:
                self.restoreGeometry(geometry)
            elif self.dock_geometry is not None:
                x, y, w, h = self.dock_geometry
                self.setGeometry(x, y, w, h)

        self._validate_geometry_on_screen()
        
        # 2. Restore the slider values
        # type=int matters, otherwise the value is read as a string
        saved_gain = self.settings.value("gain", 200, type=int)
        saved_contrast = self.settings.value("contrast", 20, type=int)
        
        self.gain_slider.setValue(saved_gain)
        self.contrast_slider.setValue(saved_contrast)
        
        # 3. Restore the centre frequency and offset
        # Try radioterminal's offset file first (the active mode); otherwise
        # keep the config default set in __init__
        file_center = None
        file_offset = None
        try:
            if os.path.exists(self.offset_file):
                with open(self.offset_file, 'r') as f:
                    lines = f.read().strip().split('\n')
                if len(lines) >= 2:
                    raw_c = float(lines[0])
                    file_center = raw_c if raw_c > 0.01 else None
                    file_offset = float(lines[1])
                elif len(lines) == 1:
                    file_offset = float(lines[0])
        except Exception:
            pass

        if file_offset is not None:
            self.offset_hz = file_offset
        self._last_offset_hz = self.offset_hz

        # Adopt a centre the terminal has already published (its offset file);
        # otherwise keep the config default.  The centre frequency is deliberately
        # NOT restored from QSettings: the modem owns the frequency at startup, and
        # a stale click saved by a previous waterfall session must not retune it.
        # (Found once: both stations restored 1399.66 Hz from an old test
        # session, the terminal read it back as if the operator had clicked, and
        # the QSO ran with both receivers 100 Hz off the transmitters.)
        if file_center is not None:
            self.center_freq = max(self.f_min, min(self.f_max, file_center))
            self._last_file_center = self.center_freq

        self._update_lines()
        self.write_freq_to_file()
        self._wf_log("Settings loaded OK")

    def closeEvent(self, event):
        geo = self.geometry()
        self._wf_log(f"Closing: saving geometry {geo.x()},{geo.y()} {geo.width()}x{geo.height()}")
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("gain", self.gain_slider.value())
        self.settings.setValue("contrast", self.contrast_slider.value())
        self.settings.setValue("offset_hz", self.offset_hz)
        self._wf_log("Settings saved")
        
        self.stream.stop()
        self.stream.close()
        event.accept()

    def audio_callback(self, indata, frames, time, status):
        self.latest_chunk = indata[:, 0].copy()

    def _check_offset_file(self):
        """Read center freq and offset from file written by radioterminal."""
        try:
            if not os.path.exists(self.offset_file):
                return
            with open(self.offset_file, 'r') as f:
                lines = f.read().strip().split('\n')
            if len(lines) >= 2:
                raw_center = float(lines[0])
                new_offset = float(lines[1])
            else:
                raw_center = 0.0
                new_offset = float(lines[0])
            new_center = raw_center if raw_center > 0.01 else None
            if new_center is None:
                self._last_file_center = 0.0
            center_changed = (new_center is not None
                              and abs(new_center - self._last_file_center) > 0.01)
            offset_changed = abs(new_offset - self._last_offset_hz) > 0.01
            if not center_changed and not offset_changed:
                return
            if offset_changed:
                self.offset_hz = new_offset
                self._last_offset_hz = new_offset
            if center_changed:
                self._last_file_center = new_center
                self.center_freq = max(self.f_min, min(self.f_max, new_center))
                self.write_freq_to_file()
            self._update_lines()
        except Exception:
            pass

    def _update_lines(self):
        """Clamp the edge frequencies to the plot range and move all six marker lines."""
        self.side_freqs = [max(self.f_min, min(self.f_max, f))
                           for f in (self.center_freq - self.offset_hz, self.center_freq + self.offset_hz)]
        self.center_line_spectrum.setValue(self.center_freq)
        self.center_line_waterfall.setValue(self.center_freq)
        for i, side_freq in enumerate(self.side_freqs):
            self.side_lines_spectrum[i].setValue(side_freq)
            self.side_lines_waterfall[i].setValue(side_freq)

    def update_plot(self):
        self._check_offset_file()
        if self.latest_chunk is None: return

        self.audio_buffer = np.roll(self.audio_buffer, -len(self.latest_chunk))
        self.audio_buffer[-len(self.latest_chunk):] = self.latest_chunk

        gain = self.gain_slider.value()      
        contrast = self.contrast_slider.value()

        # FFT
        fft_res = np.abs(np.fft.rfft(self.audio_buffer * self.fft_window))
        fft_roi = fft_res[self.idx_min:self.idx_max]

        # dB and levels
        db_data = 20 * np.log10(fft_roi + 1e-9) 
        pixel_vals = db_data + gain
        pixel_vals = pixel_vals * (contrast / 10.0)
        pixel_vals = np.clip(pixel_vals, 0, 255).astype(np.uint8)

        # Scroll the waterfall
        self.waterfall_data[:, :-1] = self.waterfall_data[:, 1:] 
        self.waterfall_data[:, -1] = pixel_vals                  

        # Update the image
        self.img_item.setImage(self.waterfall_data, autoLevels=False, levels=(0, 255))
        self.img_item.setRect(QRectF(self.f_min, 0, self.f_max - self.f_min, self.history_len))
        
        # Update the line plot
        self.curve.setData(self.freq_axis, pixel_vals)

        # VU
        rms = np.sqrt(np.mean(self.latest_chunk**2))
        vu_val = int(np.clip((20 * np.log10(rms + 1e-9) + 60) * 2, 0, 100))
        self.vu_bar.setValue(vu_val)
        
        self.latest_chunk = None
    
    
    def set_center_freq(self, freq: float):
        """Set the centre frequency and update all lines"""
        try:
            # Clamp the frequency to the valid range
            self.center_freq = max(self.f_min, min(self.f_max, float(freq)))
            self._update_lines()
            print(f"[DEBUG] set_center_freq: {self.center_freq:.2f} Hz, edge lines: {self.side_freqs[0]:.2f}, {self.side_freqs[1]:.2f}")
            # Write to the file
            self.write_freq_to_file()
            print(f"[DEBUG] Lines updated and file written")
        except Exception as e:
            print(f"[ERROR] Could not set center frequency: {e}")
            traceback.print_exc()
    
    
    def write_freq_to_file(self):
        """Write the centre frequency to the file for radioterminal.py"""
        try:
            with open(self.freq_file, 'w') as f:
                f.write(f"{self.center_freq:.2f}\n")
        except Exception as e:
            print(f"[ERROR] Could not write frequency to file: {e}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--search", type=str)
    parser.add_argument("--in", dest="in_dev", type=int)
    parser.add_argument("--dock-x", dest="dock_x", type=int)
    parser.add_argument("--dock-y", dest="dock_y", type=int)
    parser.add_argument("--dock-w", dest="dock_w", type=int)
    parser.add_argument("--dock-h", dest="dock_h", type=int)
    parser.add_argument("--mode", type=str, default="docked", choices=["docked", "floating"])
    args = parser.parse_args()

    dev_id = None
    dev_name = "Default"
    devices = sd.query_devices()

    if args.search:
        for i, d in enumerate(devices):
            if args.search.lower() in d['name'].lower() and d['max_input_channels']>0:
                dev_id = i; dev_name = d['name']; break
    elif args.in_dev is not None:
        dev_id = args.in_dev
        try: dev_name = devices[dev_id]['name']
        except: pass
    
    if dev_id is None:
        print("Using the default input.")
        dev_id = sd.default.device[0]

    app = QApplication(sys.argv)
    dock_geometry = None
    if None not in (args.dock_x, args.dock_y, args.dock_w, args.dock_h):
        dock_geometry = (args.dock_x, args.dock_y, args.dock_w, args.dock_h)
    window = WaterfallWindow(dev_id, dev_name, dock_geometry=dock_geometry, dock_mode=args.mode)
    window.show()
    sys.exit(app.exec_())
