# -*- coding: utf-8 -*-
"""体检工具：字幕跟视频对不上时，先跑这个。

它做三件事：
1. 同时监听你电脑上所有声卡，画出各自的音量条 —— 一眼看出视频的声音到底从哪块卡出来
2. 把最响的那块录 6 秒，跑一遍识别，打印每句话的置信度指标
3. 给出结论：是没抓到声音、抓错了声卡、还是识别被当成噪声拦掉了

用法：
    doctor.bat                 （会提示你先开始播视频）
    python doctor.py -s 10     （采集 10 秒）
"""

import argparse
import sys
import time

import numpy as np

sys.path.insert(0, '.')

from capture import (SILENCE_RMS, _resample, _short, all_loopback_mics,
                     measure_all)

BAR = 30


def _bar(level):
    n = int(min(1.0, level / 0.25) * BAR)
    return '█' * n + '·' * (BAR - n)


def _listen_one(mic, seconds=6.0, block_ms=50):
    """从指定设备录一段，返回 16k 单声道。"""
    chunks = []
    block = int(48000 * block_ms / 1000)
    with mic.recorder(samplerate=48000, channels=2, blocksize=block) as rec:
        t_end = time.time() + seconds
        while time.time() < t_end:
            data = rec.record(numframes=block)
            if data is None or len(data) == 0:
                continue
            mono = data.mean(axis=1) if data.ndim > 1 else data
            mono = np.asarray(mono, dtype=np.float32)
            chunks.append(_resample(mono, 48000, 16000))
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('-s', '--seconds', type=float, default=8.0)
    ap.add_argument('-l', '--lang', default='en')
    args = ap.parse_args()

    mics = all_loopback_mics(include_unreliable=True)
    if not mics:
        print('没有找到可采集的声卡。')
        return

    default = ''
    try:
        import soundcard as sc
        default = sc.default_speaker().name
    except Exception:  # noqa: BLE001
        pass

    print('=' * 66)
    print('第 1 步：找出哪块声卡在出声（%d 块，共 %.0f 秒）' % (len(mics), args.seconds))
    print('=' * 66)
    print('现在请打开你要看的那个视频，正常播放，让声音响起来。')
    for i in range(3, 0, -1):
        print('  %d…' % i, end='\r', flush=True)
        time.sleep(1)
    print('  开始采集              ')

    def tick(levels):
        parts = []
        for name, _ in mics:
            parts.append('%s %s %.3f' % (_short(name, 14), _bar(levels.get(name, 0)),
                                         levels.get(name, 0)))
        print(' | '.join(parts), flush=True)

    levels = measure_all(args.seconds, on_progress=tick)
    best_name = levels.pop('__prefer__', '')
    if levels:
        real_best = max(levels, key=lambda k: levels[k])
        best_peak = levels[real_best]
    else:
        real_best, best_peak = '', 0.0

    print()
    print('-' * 66)
    print('各设备最大音量：')
    for name, p in sorted(levels.items(), key=lambda kv: -kv[1]):
        mark = '  ← 默认设备' if name == default else ''
        print('  %.4f  %s%s' % (p, name, mark))
    print('-' * 66)

    if best_peak < SILENCE_RMS:
        print('\n结论：这段时间没有任何一块声卡有声音。')
        print('  · 视频是不是没在播放，或者播放器静音了？')
        print('  · 系统音量是不是 0？')
        print('  · 声音是不是走了蓝牙耳机（蓝牙设备有时不出现在环回列表里）？')
        print('开着视频再跑一次。')
        return

    print('\n在出声的设备: %s（峰值 %.4f）' % (real_best, best_peak))
    if default and real_best != default:
        print('注意：它不是 Windows 的默认设备（默认是 %s）。' % default)
        print('      以前版本只抓默认设备，所以会听到"别的 Stream"、字幕跟视频对不上。')
        print('      新版本会自动跟着这块卡走，不用你手动改。')

    # ---------------- 第 2 步 ----------------
    print()
    print('=' * 66)
    print('第 2 步：从这块声卡录 6 秒，跑一遍识别')
    print('=' * 66)
    mic = dict(mics)[real_best]
    audio = _listen_one(mic, 6.0)
    peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
    print('录音 %.1f 秒，峰值 %.4f' % (len(audio) / 16000.0, peak))
    if peak < 1e-6:
        print('这段是纯静音，没法识别。确认视频还在放。')
        return

    from asr import Transcriber
    from mt import Translator

    print('\n加载识别模型…')
    asr = Transcriber('models/faster-whisper-small', args.lang, 10).load()
    asr.transcribe(np.zeros(1600, dtype=np.float32))

    print('\n--- 语文按 %s 识别 ---' % args.lang)
    d = asr.transcribe_detail(audio)
    for s in d['segments']:
        flag = ('丢弃(%s)' % s['reason']) if s['reason'] else '保留'
        print('  [%s] no_speech=%s logprob=%s cr=%s | %s'
              % (flag, s['no_speech'], s['logprob'], s['cr'], s['text'][:60]))
    print('\n识别结果: %s' % (d['text'] or '（全部被过滤，没有可用文字）'))

    print('\n--- 自动判断语言 ---')
    auto = Transcriber('models/faster-whisper-small', 'auto', 10)
    auto._model = asr._model
    da = auto.transcribe_detail(audio)
    print('  判定为 %s（把握 %.0f%%），识别文本: %s'
          % (da['lang'], da['lang_prob'] * 100, (da['text'] or '空')[:70]))

    if d['text']:
        print('\n加载翻译模型…')
        tr = Translator('models/opus-mt-en-zh').load()
        print('  中文: %s' % tr.translate(d['text']))

    # ---------------- 结论 ----------------
    print()
    print('=' * 66)
    print('结论')
    print('=' * 66)
    if da['lang'] != args.lang and da['lang_prob'] > 0.6:
        print('· 这段声音其实是 %s，不是 %s。硬当英语识别，出来的就是毫不相干的句子。'
              % (da['lang'], args.lang))
        print('  换一部英语片源再试，或者把 config.json 的 language 改成 %s。' % da['lang'])
    elif not d['text']:
        print('· 有声音，但都被置信度过滤拦掉了 —— 说明这段是音乐/噪声，模型听不出人声。')
        print('  如果画面里确实有人在说英语，把这段音频发我，我按实际情况调阈值。')
    elif d['text']:
        print('· 识别链路正常。上面那句就是程序会显示的字幕内容，')
        print('  你自己核对：它和这 6 秒里听到的话是否一致。')
        print('  一致 → 识别没问题，之前对不上是因为抓错了声卡（新版本已修）。')
        print('  不一致 → 把上面整段输出发我。')
    print('\n（日志可以全选复制，发给我看）')


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
