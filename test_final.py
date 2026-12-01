# -*- coding: utf-8 -*-
"""最终验证：长连接 + MID 增量翻译 + 本地VAD(520ms)主动断句。

验证两点：
1. MID_TEXT 中间结果稳定时，增量翻译能触发（边说边出中文）
2. FIN_TEXT 定稿后精翻覆盖

这是"边说边出中文"的完整闭环。"""

import time
import wave

import numpy as np

from stream_asr import StreamASR, SAMPLE_RATE
from vad import Segmenter

API_KEY = '<QIANFAN_API_KEY>'
SECRET_KEY = '<QIANFAN_SECRET_KEY>'


def main():
    w = wave.open('sample.wav', 'rb')
    raw = w.readframes(w.getnframes())
    pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    n = int(len(pcm) * SAMPLE_RATE / w.getframerate())
    pcm = np.interp(np.linspace(0, len(pcm) - 1, n), np.arange(len(pcm)), pcm).astype(np.float32)
    pcm16 = (np.clip(pcm, -1, 1) * 32767.0).astype(np.int16).tobytes()

    t0 = time.time()
    seg = Segmenter()
    mid_state = {'text': '', 'stable_since': 0.0, 'last_translate': 0.0,
                 'translated_text': ''}

    def ts():
        return '%.2f' % (time.time() - t0)

    def maybe_translate(text):
        text = (text or '').strip()
        if not text:
            return
        now = time.time()
        if text != mid_state['text']:
            mid_state['text'] = text
            mid_state['stable_since'] = now
        stable = (now - mid_state['stable_since']) >= 0.35
        min_interval_ok = (now - mid_state['last_translate']) >= 1.0
        if not stable or not min_interval_ok or len(text) < 4:
            return
        if text == mid_state['translated_text']:
            return
        mid_state['last_translate'] = now
        mid_state['translated_text'] = text
        print('[%ss]  ★增量翻译触发: %s' % (ts(), text), flush=True)

    def on_mid(text):
        print('[%ss] MID: %s' % (ts(), text), flush=True)
        maybe_translate(text)

    def on_final(text):
        text = (text or '').strip()
        if text:
            print('[%ss] FIN(定稿精翻): %s' % (ts(), text), flush=True)
            mid_state['text'] = ''
            mid_state['stable_since'] = 0.0
            mid_state['translated_text'] = ''

    def on_err(msg):
        print('[%ss] ERR: %s' % (ts(), msg), flush=True)

    asr = StreamASR(API_KEY, secret_key=SECRET_KEY,
                    on_mid=on_mid, on_final=on_final, on_error=on_err)
    asr.start()
    time.sleep(0.5)

    frame_bytes = asr.frame_bytes
    i = 0
    print('开始按实时节奏喂入…', flush=True)
    while i < len(pcm16):
        chunk = pcm16[i:i + frame_bytes]
        asr.feed(chunk)
        i += frame_bytes
        pcm_f = np.frombuffer(chunk, dtype=np.int16).astype(np.float32) / 32768.0
        for _ in seg.push(pcm_f):
            print('[%ss]  本地VAD停顿 → cut()' % ts(), flush=True)
            asr.cut()
        time.sleep(asr.frame_ms / 1000.0)
    print('[%ss] 音频喂完' % ts(), flush=True)
    time.sleep(5.0)
    asr.stop()
    print('done', flush=True)


if __name__ == '__main__':
    main()
