# -*- coding: utf-8 -*-
"""用 soundcard 播放 wav。

    python play_test.py                 # 播到默认扬声器
    python play_test.py sample.wav Realtek   # 播到名字含 Realtek 的扬声器
"""

import sys
import wave

import numpy as np
import soundcard as sc


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else 'sample.wav'
    match = sys.argv[2] if len(sys.argv) > 2 else ''
    with wave.open(path, 'rb') as fh:
        ch, sw, sr = fh.getnchannels(), fh.getsampwidth(), fh.getframerate()
        raw = fh.readframes(fh.getnframes())
    pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        pcm = pcm.reshape(-1, ch).mean(axis=1)
    if sr != 48000:
        n = int(len(pcm) * 48000 / float(sr))
        pcm = np.interp(np.linspace(0, len(pcm) - 1, n), np.arange(len(pcm)), pcm).astype(np.float32)

    if match:
        cands = [s for s in sc.all_speakers() if match.lower() in s.name.lower()]
        if not cands:
            print('没有名字含 %r 的扬声器' % match)
            sys.exit(1)
        spk = cands[0]
    else:
        spk = sc.default_speaker()
    print('播放到: %s' % spk.name, flush=True)
    spk.play(pcm, samplerate=48000)
    print('播放结束', flush=True)


if __name__ == '__main__':
    main()
