# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_submodules

hiddenimports = ['config', 'rt_wav', 'rt_polarity', 'rt_config_defaults', 'rt_menu', 'rt_modes', 'rt_rxtext', 'rt_rxview', 'rt_txplay', 'scamp_modem', 'scamp_protocol', 'olivia_modem', 'olivia_protocol', 'olivia_sync', 'olivia_sync_tones', 'css_modem', 'css_protocol', 'css_sync', 'fhss_modem', 'fhss_protocol', 'fhss_sync', 'ifkp_modem', 'ifkp_protocol', 'ifkp_psk', 'ifkp_sync', 'bs_modem', 'bs_protocol', 'bs_sync', 'rattlegram_modem', 'rattlegram_protocol', 'rattlegram_sync', 'rghf_modem', 'rghf_protocol', 'rghf_sync', 'rghfarq_modem', 'rghfarq_protocol', 'rghfarq_sync', 'fec_api', 'fec_viterbi', 'fec_rs', 'fec_golay', 'fec_turbo', 'fec_ldpc', 'fec_polar', 'fec_bch', 'fec_walsh', 'fec_deep', 'fec_fountain', 'fec_harq', 'rtty_modem', 'rtty_protocol', 'vgr4fsk_modem', 'vgr4fsk_protocol', 'lightfhss_modem', 'lightfhss_protocol', 'lightfhss_sync', 'wintor', 'wintor_modem', 'wintor_phy', 'wintor_phy_v2', 'wintor_link', 'wintorfec', 'wintorfec_conv', 'wintorfec_modem', 'wintorfec_phy', 'rsid', 'hf_channel', 'waterfall_id', 'waterfall_id_font', 'cat_control', 'com_ptt', 'serial', 'serial.tools.list_ports', 'sounddevice', 'soundfile', 'scipy.signal', 'matplotlib.backends.backend_tkagg']
hiddenimports += collect_submodules('scipy._external')


a = Analysis(
    ['radioterminal.py'],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['sklearn', 'pandas', 'torch', 'torchvision', 'torchaudio', 'sympy', 'networkx', 'jax', 'jaxlib', 'cupy', 'numexpr'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='radioterminal',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='radioterminal',
)
