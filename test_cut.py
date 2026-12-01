# -*- coding: utf-8 -*-
"""验证新架构：长连接 + MID 增量翻译 + 本地 VAD 主动断句(cut)。

关键验证点：
1. MID_TEXT 实时返回英文
2. 本地 VAD 检测到停顿 → cut() 主动断句 → 百度立即出 FIN_TEXT（不等它自己慢吞吞断句）
3. 增量翻译去抖器能在 MID 文本稳定时触发翻译

用 sample.wav（11.6s 连续新闻）+ 手动模拟本地 VAD 的 cut 时机。"""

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
    cuts = {'n': 0}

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
        print('[%ss]  ★ 增量翻译: %s' % (ts(), text), flush=True)

    def on_mid(text):
        print('[%ss] MID: %s' % (ts(), text), flush=True)
        maybe_translate(text)

    def on_final(text):
        text = (text or '').strip()
        if text:
            print('[%ss] FIN(定稿): %s' % (ts(), text), flush=True)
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
    print('开始按实时节奏喂入 + 本地 VAD 检测停顿主动断句…', flush=True)
    while i < len(pcm16):
        chunk = pcm16[i:i + frame_bytes]
        asr.feed(chunk)
        i += frame_bytes
        # 用本地 VAD 检测停顿：切出句子就主动 cut 断句
        pcm_f = np.frombuffer(chunk, dtype=np.int16).astype(np.float32) / 32768.0
        for _ in seg.push(pcm_f):
            cuts['n'] += 1
            print('[%ss]  本地VAD检测到停顿 → cut() 主动断句 #%d' % (ts(), cuts['n']), flush=True)
            asr.cut()
        time.sleep(asr.frame_ms / 1000.0)
    print('[%ss] 音频喂完，共主动断句 %d 次' % (ts(), cuts['n']), flush=True)
    time.sleep(6.0)
    asr.stop()
    print('done', flush=True)


if __name__ == '__main__':
    main()
