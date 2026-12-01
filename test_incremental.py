# -*- coding: utf-8 -*-
"""测试长连接流式 + MID_TEXT 增量翻译的真实时序。

喂 sample.wav 给长连接，模拟 main.py 里的 on_mid 增量翻译去抖逻辑，
打印每个 MID_TEXT 及其是否触发翻译、FIN_TEXT 定稿，验证"边说边出中文"的可行性。"""

import time
import wave

import numpy as np

from stream_asr import StreamASR, SAMPLE_RATE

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
        stable = (now - mid_state['stable_since']) >= 0.4
        min_interval_ok = (now - mid_state['last_translate']) >= 1.2
        if not stable or not min_interval_ok or len(text) < 4:
            return
        if text == mid_state['translated_text']:
            return
        mid_state['last_translate'] = now
        mid_state['translated_text'] = text
        print('[%ss]  ★ 触发增量翻译: %s' % (ts(), text), flush=True)

    def on_mid(text):
        print('[%ss] MID: %s' % (ts(), text), flush=True)
        maybe_translate(text)

    def on_final(text):
        text = (text or '').strip()
        if text:
            print('[%ss] FIN(定稿,精翻): %s' % (ts(), text), flush=True)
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
    print('开始按实时节奏喂 %d 字节/帧…' % frame_bytes, flush=True)
    while i < len(pcm16):
        asr.feed(pcm16[i:i + frame_bytes])
        i += frame_bytes
        time.sleep(asr.frame_ms / 1000.0)
    print('[%ss] 音频喂完' % ts(), flush=True)
    time.sleep(5.0)
    asr.stop()
    print('done', flush=True)


if __name__ == '__main__':
    main()
