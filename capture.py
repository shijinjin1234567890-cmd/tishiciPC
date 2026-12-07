# -*- coding: utf-8 -*-
"""系统声音采集（Windows 环回 / WASAPI loopback）。

不需要虚拟声卡，直接抓"扬声器正在播放的声音"。

关键点：一台电脑常常有好几块声卡（主板、USB 音箱、显示器 HDMI、耳机），
视频的声音不一定从 Windows 的"默认扬声器"出来。所以这里同时打开**所有**环回设备，
自动挑当前真正在出声的那块送进识别，别的没声音就随时切过去。

采集到的 48kHz 立体声先做抗混叠低通，再降到 16kHz 单声道。
"""

import threading
import time

import numpy as np

TARGET_SR = 16000
FRAME_MS = 40    # 采集块 40ms：让声音即到即送，压降实时字幕的送达延迟。
                 # 原来 100ms 是为减少 rec.record 调用、防 WASAPI data discontinuity，
                 # 但实测 100ms 本身就会引入固定 100ms 延迟；40ms 在稳定时钟源
                 # （环回）下足够安全，discontinuity 主要是设备时钟漂移导致，与块大小关系不大。
SILENCE_RMS = 0.004      # 低于 -48dBFS 视为没声音


# ----------------------------------------------------------------------
def _lowpass(x, sr, cutoff, taps=63):
    """窗函数法 FIR 低通。降采样前必须做，否则高频会折返成噪声。"""
    if len(x) == 0:
        return x
    n = np.arange(taps) - (taps - 1) / 2.0
    h = np.sinc(2.0 * cutoff / sr * n) * np.hamming(taps)
    s = h.sum()
    if s == 0:
        return x
    h = (h / s).astype(np.float32)
    return np.convolve(x, h, mode='same').astype(np.float32)


def _resample(x, src_sr, dst_sr):
    """先抗混叠再重采样（原来直接 np.interp 会把高频折进语音频段）。"""
    if src_sr == dst_sr or len(x) == 0:
        return np.asarray(x, dtype=np.float32)
    if src_sr > dst_sr:
        x = _lowpass(x, src_sr, cutoff=dst_sr * 0.45)
    n_out = int(round(len(x) * dst_sr / float(src_sr)))
    if n_out <= 1:
        return np.zeros(0, dtype=np.float32)
    idx = np.linspace(0.0, len(x) - 1.0, n_out, dtype=np.float32)
    return np.interp(idx, np.arange(len(x), dtype=np.float32), x).astype(np.float32)


def _short(name, limit=22):
    """把 '扬声器 (2- Realtek(R) Audio)' 缩成 'Realtek(R) Audio' 之类。"""
    s = (name or '').strip()
    for pre in ('扬声器 (', 'Speakers (', '耳机 (', 'Headphones ('):
        if s.startswith(pre):
            s = s[len(pre):]
            if s.endswith(')'):
                s = s[:-1]
            break
    s = s.replace('[Loopback]', '').strip()
    return s if len(s) <= limit else s[:limit - 1] + '…'


def list_loopbacks():
    """列出可用于环回采集的设备，便于排查。蓝牙/耳机类会标注「环回不可靠」。"""
    import soundcard as sc

    lines = []
    for spk in sc.all_speakers():
        try:
            mic = sc.get_microphone(id=str(spk.name), include_loopback=True)
            tag = '（蓝牙/耳机，环回不可靠，采集时已排除）' \
                if _is_unreliable_loopback(spk.name) else ''
            lines.append('扬声器: %s -> 环回设备: %s%s' % (spk.name, mic.name, tag))
        except Exception as exc:  # noqa: BLE001
            lines.append('扬声器: %s -> 不可用 (%s)' % (spk.name, exc))
    return lines


# 蓝牙耳机（如 OPPO Enco R5）在 Windows 下的环回采集有硬伤：一旦连接，
# 它同时注册为扬声器+麦克风，环回端点会错误映射到「耳机麦克风」输入，
# 导致抓到的是房间里说话声而不是系统播放声。所以这里直接把蓝牙/耳机类
# 设备从环回候选里排除，只保留主板声卡（Realtek/扬声器）等可靠的环回源。
_BLUETOOTH_HINTS = ('enco', 'airpod', 'buds', 'bluetooth', '蓝牙',
                    'headset', '耳机', 'earphone', 'wh-', 'wf-', 'oppo',
                    'huawei', 'xiaomi', 'redmi', 'mi ')


def _is_unreliable_loopback(name):
    n = (name or '').lower()
    for h in _BLUETOOTH_HINTS:
        if h in n:
            return True
    return False


def all_loopback_mics(include_unreliable=False):
    """[(显示名, mic 对象)]，只返回能打开的环回设备。

    include_unreliable=True 时把蓝牙/耳机等环回不可靠的设备也列出来，
    仅供 doctor.py 排查展示用；默认采集时排除它们。
    """
    import soundcard as sc

    out = []
    for spk in sc.all_speakers():
        if not include_unreliable and _is_unreliable_loopback(spk.name):
            continue
        try:
            mic = sc.get_microphone(id=str(spk.name), include_loopback=True)
        except Exception:  # noqa: BLE001
            continue
        out.append((spk.name, mic))
    return out


def measure_all(seconds=8.0, on_progress=None, block_ms=50):
    """并行测所有环回设备的电平，用来找出"到底哪块声卡在出声"。

    返回 {设备名: 峰值}。
    """
    import soundcard as sc

    mics = all_loopback_mics()
    if not mics:
        return {}
    try:
        prefer = sc.default_speaker().name
    except Exception:  # noqa: BLE001
        prefer = ''

    peak = {name: 0.0 for name, _ in mics}
    stop = threading.Event()

    def worker(name, mic):
        try:
            block = int(48000 * block_ms / 1000)
            with mic.recorder(samplerate=48000, channels=2, blocksize=block) as rec:
                while not stop.is_set():
                    data = rec.record(numframes=block)
                    if data is None or len(data) == 0:
                        continue
                    mono = data.mean(axis=1) if data.ndim > 1 else data
                    p = float(np.max(np.abs(mono))) if len(mono) else 0.0
                    if p > peak[name]:
                        peak[name] = p
        except Exception:  # noqa: BLE001
            pass

    threads = [threading.Thread(target=worker, args=(n, m), daemon=True)
               for n, m in mics]
    for t in threads:
        t.start()

    t_end = time.time() + seconds
    while time.time() < t_end:
        time.sleep(0.5)
        if on_progress:
            on_progress(dict(peak))
    stop.set()
    time.sleep(block_ms / 1000.0 + 0.1)
    return dict(peak, __prefer__=prefer)


# ----------------------------------------------------------------------
class _Worker(object):
    """一块声卡一个采集线程。"""

    def __init__(self, name, mic, capture):
        self.name = name
        self.mic = mic
        self.cap = capture
        self.rms = 0.0
        self.alive = True
        self.error = None
        self._t = threading.Thread(target=self._run, name='cap-' + name, daemon=True)

    def start(self):
        self._t.start()

    def _run(self):
        cap = self.cap
        block = cap.block
        try:
            with self.mic.recorder(samplerate=cap.samplerate, channels=2,
                                   blocksize=block) as rec:
                while not cap._stop.is_set():
                    try:
                        data = rec.record(numframes=block)
                    except Exception as exc:  # noqa: BLE001
                        self.error = str(exc)
                        self.alive = False
                        return
                    if data is None or len(data) == 0:
                        continue
                    mono = data.mean(axis=1) if data.ndim > 1 else data
                    mono = np.asarray(mono, dtype=np.float32)
                    self.rms = 0.7 * self.rms + 0.3 * float(
                        np.sqrt(np.mean(np.square(mono))) + 1e-12)
                    if not cap.is_selected(self.name):
                        continue
                    pcm = _resample(mono, cap.samplerate, TARGET_SR)
                    if len(pcm):
                        try:
                            cap.on_frames(pcm)
                        except Exception:  # noqa: BLE001
                            pass
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc)
            self.alive = False


class LoopbackCapture(object):
    """同时打开所有环回设备，自动跟随"正在出声"的那块。"""

    def __init__(self, on_frames, samplerate=48000, block_ms=FRAME_MS,
                 on_switch=None, auto=True, min_rms=SILENCE_RMS,
                 switch_ratio=1.8):
        self.on_frames = on_frames
        self.on_switch = on_switch
        self.samplerate = samplerate
        self.block = int(samplerate * block_ms / 1000)
        self.auto = auto
        self.min_rms = min_rms
        self.switch_ratio = switch_ratio

        self._stop = threading.Event()
        self._workers = {}
        self._lock = threading.Lock()
        self._selected = None
        self._silent_since = 0.0
        self.error = None
        self.device_name = ''

    # ------------------------------------------------------------------
    def is_selected(self, name):
        return name == self._selected

    @property
    def short_name(self):
        return _short(self.device_name)

    def start(self):
        import soundcard as sc

        try:
            self._prefer = sc.default_speaker().name
        except Exception:  # noqa: BLE001
            self._prefer = ''

        mics = all_loopback_mics()
        if not mics:
            self.error = '没有找到任何可采集的扬声器'
            return self

        for name, mic in mics:
            w = _Worker(name, mic, self)
            self._workers[name] = w
            w.start()

        # 先盯住默认扬声器，保证静音段也能连续送给分段器
        self._selected = self._prefer if self._prefer in self._workers \
            else mics[0][0]
        self.device_name = self._selected

        if self.auto:
            threading.Thread(target=self._select_loop, name='cap-select',
                             daemon=True).start()
        return self

    def stop(self):
        self._stop.set()

    # ------------------------------------------------------------------
    def _select_loop(self):
        while not self._stop.is_set():
            time.sleep(0.3)
            with self._lock:
                ws = list(self._workers.values())
            if not ws:
                continue
            cur = self._workers.get(self._selected)
            live = [w for w in ws if w.alive and w.rms >= self.min_rms]
            best = max(live, key=lambda w: w.rms) if live else None

            target = cur
            if cur is None or not cur.alive:
                target = best or (ws[0] if ws else None)
            elif cur.rms < self.min_rms:
                # 当前这块没声音了：别的有声音就切，连续 1 秒才切，避免抖动
                if not self._silent_since:
                    self._silent_since = time.time()
                elif best is not None and best is not cur \
                        and time.time() - self._silent_since > 1.0:
                    target = best
            else:
                self._silent_since = 0.0
                if best is not None and best is not cur \
                        and best.rms > cur.rms * self.switch_ratio:
                    target = best

            if target is not None and target.name != self._selected:
                self._switch(target.name)

    def _switch(self, name):
        self._selected = name
        self.device_name = name
        self._silent_since = 0.0
        print('[audio] 切换到: %s' % name, flush=True)
        if self.on_switch:
            try:
                self.on_switch(name)
            except Exception:  # noqa: BLE001
                pass
