# -*- coding: utf-8 -*-
"""离线测百度流式 ASR 的真实时序：把 sample.wav 按 80ms 实时节奏喂入，
打印每个 MID_TEXT / FIN_TEXT 出现的时间点（相对音频开始），
用于定位"英文实时性"和"翻译触发延迟"到底卡在哪一环。"""

import json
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
    # 22050 -> 16000
    n = int(len(pcm) * SAMPLE_RATE / w.getframerate())
    pcm = np.interp(np.linspace(0, len(pcm) - 1, n), np.arange(len(pcm)), pcm).astype(np.float32)
    pcm16 = (np.clip(pcm, -1, 1) * 32767.0).astype(np.int16).tobytes()

    t0 = time.time()

    def ts():
        return '%.2f' % (time.time() - t0)

    def on_mid(text):
        print('[%ss] MID: %s' % (ts(), text[:60]), flush=True)

    def on_final(text):
        print('[%ss] FIN: %s' % (ts(), text[:80]), flush=True)

    def on_err(msg):
        print('[%ss] ERR: %s' % (ts(), msg), flush=True)

    asr = StreamASR(API_KEY, secret_key=SECRET_KEY,
                    on_mid=on_mid, on_final=on_final, on_error=on_err)
    asr.start()
    time.sleep(0.5)  # 等连接建立 + START

    frame_bytes = asr.frame_bytes
    i = 0
    dur = len(pcm16) / frame_bytes * (asr.frame_ms / 1000.0)
    print('音频总长 %.2fs，开始按实时节奏喂入…' % dur, flush=True)
    while i < len(pcm16):
        chunk = pcm16[i:i + frame_bytes]
        asr.feed(chunk)
        i += frame_bytes
        time.sleep(asr.frame_ms / 1000.0)
    print('[%ss] 音频喂完，等尾帧结果…' % ts(), flush=True)
    time.sleep(5.0)
    asr.stop()
    print('done', flush=True)


if __name__ == '__main__':
    main()
