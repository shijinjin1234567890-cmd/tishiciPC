# -*- coding: utf-8 -*-
"""能量法语音分段：把连续音频切成"一句一句"，交给识别模型。

设计要点：
- 保留 250ms 预卷，避免句首辅音被切掉
- 静音超过 400ms 判定一句结束；连续说话超过 6 秒强制切分
- 噪声底噪自适应，安静房间和嘈杂环境都能用
- 门控 1.9 倍底噪（参考手机端 1.6 倍思路），比旧的 2.6 倍更能抓 BGM 里的人声
- 断句激进是为了压低字幕延迟：人一停嘴就尽快切句送识别，减少 2 秒等待
  （静音阈值 400ms 是折中：比 520ms 更快出定稿，又不会像 280ms 那样切碎短句）
"""

import collections

import numpy as np

SR = 16000


class Segmenter(object):
    def __init__(self, sr=SR, frame_ms=30, preroll_ms=250, silence_ms=400,
                 min_speech_ms=360, max_utt_s=6.0):
        self.sr = sr
        self.frame_len = int(sr * frame_ms / 1000)
        self.frame_ms = frame_ms
        self.silence_frames = max(1, int(silence_ms / frame_ms))
        self.min_speech_frames = max(1, int(min_speech_ms / frame_ms))
        self.max_frames = int(max_utt_s * 1000 / frame_ms)
        self.preroll = collections.deque(maxlen=max(1, int(preroll_ms / frame_ms)))

        self._buf = np.zeros(0, dtype=np.float32)
        self._cur = []
        self._silence_run = 0
        self._in_speech = False
        self._speech_frames = 0   # 真实语音帧数（不含预卷，也不含尾部静音）
        self._floor = 0.0025

    # ------------------------------------------------------------------
    def push(self, chunk):
        """喂入任意长度的 float32 音频，返回本次切出的句子列表。"""
        out = []
        self._buf = np.concatenate([self._buf, np.asarray(chunk, dtype=np.float32)])
        n = self.frame_len
        while len(self._buf) >= n:
            frame = self._buf[:n]
            self._buf = self._buf[n:]
            utter = self._step(frame)
            if utter is not None:
                out.append(utter)
        return out

    def flush(self):
        """停止采集时把剩下的句子吐出来。"""
        if self._in_speech and self._cur:
            utter = self._emit()
            return [utter] if utter is not None else []
        return []

    def reset(self):
        """换了声卡后重新开始，别把两段声音接成一句。底噪保留。"""
        self._buf = np.zeros(0, dtype=np.float32)
        self._cur = []
        self._silence_run = 0
        self._in_speech = False
        self._speech_frames = 0
        self.preroll.clear()

    # ------------------------------------------------------------------
    def _step(self, frame):
        rms = float(np.sqrt(np.mean(np.square(frame))) + 1e-9)
        # 底噪跟踪：向下快、向上慢
        if rms < self._floor:
            self._floor = 0.88 * self._floor + 0.12 * rms
        else:
            self._floor = 0.9995 * self._floor + 0.0005 * rms
        # 门控阈值：原 2.6 倍底噪（约 8dB）偏苛刻，BGM 大的视频里人声常被漏判。
        # 参考手机端 1.6 倍（约 4dB）思路，取 1.9 折中：既降低漏检，又靠绝对下限
        # 挡住纯 BGM/风扇声。下限 0.0045 保留，避免静音时被底噪起伏误触发。
        thr = min(max(self._floor * 1.9, 0.0045), 0.05)
        speech = rms > thr

        if speech:
            if not self._in_speech:
                self._in_speech = True
                self._cur = list(self.preroll)
                self._speech_frames = 0
            self._cur.append(frame)
            self._speech_frames += 1
            self._silence_run = 0
        elif self._in_speech:
            # 尾部静音帧也进 _cur（供归一化/保留 150ms 尾音），但不计入语音时长
            self._cur.append(frame)
            self._silence_run += 1
            if self._silence_run >= self.silence_frames:
                return self._emit()
        else:
            self.preroll.append(frame)

        if self._in_speech and len(self._cur) >= self.max_frames:
            return self._emit()
        return None

    def _emit(self):
        frames = self._cur
        tail_sil = self._silence_run
        speech_frames = self._speech_frames
        self._cur = []
        self._in_speech = False
        self._silence_run = 0
        self._speech_frames = 0
        self.preroll.clear()
        # 短句保护：按「真实语音时长」判定（不含 250ms 预卷），
        # 避免把一阵短促杂音/半个词当成一句送出去。
        if speech_frames < self.min_speech_frames:
            return None
        # 去掉尾部多余静音，只留 150ms
        keep_tail = int(150 / self.frame_ms)
        drop = max(0, tail_sil - keep_tail)
        if drop and speech_frames >= self.min_speech_frames:
            frames = frames[: len(frames) - drop]
        audio = np.concatenate(frames).astype(np.float32)
        if len(audio) < int(0.35 * self.sr):
            return None
        peak = float(np.max(np.abs(audio))) + 1e-9
        # 绝对电平太低：根本没人在说话，只有底噪
        if peak < 0.006:
            return None
        # 和底噪差不多响：多半是持续的音乐/风扇声，不是人声
        rms = float(np.sqrt(np.mean(np.square(audio))) + 1e-12)
        floor = max(self._floor, 0.0012)
        if rms < floor * 1.6 and peak < 0.05:
            return None
        # 归一化，避免系统音量过小导致识别退化；但最多放大 6 倍，
        # 免得把微弱的噪声也拉到满幅（那正是幻觉的来源）
        gain = min(1.0 / peak, 6.0)
        return (audio * gain).astype(np.float32)
