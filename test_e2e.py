# -*- coding: utf-8 -*-
"""端到端测试：本地 VAD 断句 + 逐句 recognize_once + 在线翻译。

模拟真实链路：sample.wav 经 VAD 切成一句一句，逐句发百度 ASR（发完 FINISH 立即拿结果），
再逐句在线翻译，打印每句的断句时间点、ASR 耗时、翻译耗时，验证整体延迟。"""

import time
import wave

import numpy as np

from stream_asr import recognize_once, SAMPLE_RATE
from vad import Segmenter
from online_mt import OnlineTranslator

API_KEY = '<QIANFAN_API_KEY>'
SECRET_KEY = '<QIANFAN_SECRET_KEY>'
APPID = '<BAIDU_APPID>'
SECRET = '<BAIDU_SECRET>'


def main():
    w = wave.open('sample.wav', 'rb')
    raw = w.readframes(w.getnframes())
    pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    n = int(len(pcm) * SAMPLE_RATE / w.getframerate())
    pcm = np.interp(np.linspace(0, len(pcm) - 1, n), np.arange(len(pcm)), pcm).astype(np.float32)

    seg = Segmenter()
    mt = OnlineTranslator(appid=APPID, secret=SECRET, plan='advanced')

    t0 = time.time()

    # 按 30ms 一帧喂 VAD（模拟实时采集），边喂边切句
    frame = int(SAMPLE_RATE * 0.03)
    utts = []
    for i in range(0, len(pcm), frame):
        chunk = pcm[i:i + frame]
        for u in seg.push(chunk):
            utts.append((time.time() - t0, u))
    # flush 尾部
    for u in seg.flush():
        utts.append((time.time() - t0, u))

    print('VAD 切出 %d 句：' % len(utts))
    for i, (t, u) in enumerate(utts):
        print('  [%.2fs] 句%d 时长 %.2fs' % (t, i + 1, len(u) / SAMPLE_RATE))

    # 逐句识别 + 翻译（实际运行中是边切边识别，这里串行模拟以测耗时）
    for i, (t_cut, u) in enumerate(utts):
        pcm16 = (np.clip(u, -1, 1) * 32767.0).astype(np.int16).tobytes()
        t1 = time.time()
        en, err = recognize_once(API_KEY, secret_key=SECRET_KEY, pcm_bytes=pcm16)
        t2 = time.time()
        zh = mt.translate(en) if en else ''
        t3 = time.time()
        print('\n句%d: 断句@%.2fs | ASR %.2fs | MT %.2fs | 总 %.2fs'
              % (i + 1, t_cut, t2 - t1, t3 - t2, t3 - t1))
        print('  EN: %s' % en)
        print('  ZH: %s' % zh)


if __name__ == '__main__':
    main()
