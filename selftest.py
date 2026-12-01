# -*- coding: utf-8 -*-
"""自检脚本：用本地模型跑一遍完整链路。"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402

from asr import Transcriber  # noqa: E402
from main import CONFIG, resolve_models  # noqa: E402
from mt import Translator  # noqa: E402


def main():
    cfg = dict(CONFIG)
    asr_ref, mt_ref = resolve_models(cfg)
    print('识别模型: %s' % asr_ref)
    print('翻译模型: %s' % mt_ref)

    t0 = time.time()
    asr = Transcriber(asr_ref, cfg['language'], 10).load()
    print('[1/3] Whisper 加载 %.1fs' % (time.time() - t0), flush=True)

    t0 = time.time()
    out = asr.transcribe(np.zeros(16000, dtype=np.float32))
    print('[2/3] 静音预热 %.2fs, 输出=%r' % (time.time() - t0, out), flush=True)

    t0 = time.time()
    tr = Translator(mt_ref).load()
    print('[3/3] 翻译模型加载 %.1fs' % (time.time() - t0), flush=True)

    for s in [
        'Good evening. Tonight we are looking at the new policy on artificial intelligence.',
        'The government says the rules will take effect next year.',
        'Thousands of people gathered in the square on Sunday morning.',
    ]:
        t0 = time.time()
        print('  %.2fs  %s\n         -> %s' % (time.time() - t0, s, tr.translate(s)), flush=True)

    if len(sys.argv) > 1:
        import wave

        path = sys.argv[1]
        with wave.open(path, 'rb') as fh:
            ch, sw, sr = fh.getnchannels(), fh.getsampwidth(), fh.getframerate()
            raw = fh.readframes(fh.getnframes())
        pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if ch > 1:
            pcm = pcm.reshape(-1, ch).mean(axis=1)
        if sr != 16000:
            n = int(len(pcm) * 16000 / sr)
            pcm = np.interp(np.linspace(0, len(pcm) - 1, n), np.arange(len(pcm)), pcm).astype(np.float32)
        t0 = time.time()
        en = asr.transcribe(pcm)
        t1 = time.time()
        zh = tr.translate(en) if en else ''
        print('\n音频 %.1fs -> 识别 %.2fs' % (len(pcm) / 16000.0, t1 - t0))
        print('EN: %s' % en)
        print('ZH: %s' % zh)
    print('ALL OK', flush=True)


if __name__ == '__main__':
    main()
