# -*- coding: utf-8 -*-
"""端到端延迟剖析：实时节奏喂 sample.wav → 长连接 ASR + 本地 VAD 主动断句，
打印 MID_TEXT / FIN_TEXT / cut 的时间戳，定位延迟卡在哪一环。"""
import time
import wave
import numpy as np

from vad import Segmenter
from stream_asr import StreamASR

# 读取配置里的 ASR 密钥
import json
with open('config.json', encoding='utf-8') as f:
    cfg = json.load(f)
asr_cfg = cfg.get('asr_online') or {}
AK = asr_cfg.get('api_key', '')
SK = asr_cfg.get('secret_key', '')

# 读 sample.wav，转 16k 单声道
w = wave.open('sample.wav', 'rb')
sr = w.getframerate()
raw = w.readframes(w.getnframes())
pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
if w.getnchannels() > 1:
    pcm = pcm.reshape(-1, w.getnchannels()).mean(axis=1)
w.close()

# 重采样到 16k
if sr != 16000:
    n_out = int(len(pcm) * 16000 / sr)
    pcm = np.interp(np.linspace(0, len(pcm)-1, n_out),
                    np.arange(len(pcm)), pcm).astype(np.float32)

t0 = time.time()
def ts():
    return time.time() - t0

# 本地 VAD（520ms 静音断句）
seg = Segmenter()

events = []

def on_mid(text):
    events.append(('MID', ts(), text))

def on_final(text):
    events.append(('FIN', ts(), text))

def on_err(m):
    if m:
        events.append(('ERR', ts(), m))

st = StreamASR(AK, secret_key=SK, on_mid=on_mid, on_final=on_final, on_error=on_err)
st.start()
time.sleep(1.0)  # 等建连

# 按 80ms 一帧实时喂，同时跑本地 VAD，切句时 cut
frame = int(16000 * 0.08)
idx = 0
while idx < len(pcm):
    chunk = pcm[idx:idx+frame]
    idx += frame
    pcm16 = (np.clip(chunk, -1, 1) * 32767).astype(np.int16).tobytes()
    st.feed(pcm16)
    # 本地 VAD 断句
    cut_now = bool(seg.push(chunk))
    if cut_now:
        events.append(('CUT', ts(), ''))
        st.cut()
    time.sleep(0.08)

# 音频喂完，等收尾
time.sleep(3.0)
st.stop()

print('=' * 70)
print('时间线（秒，从喂音频开始计）：')
print('=' * 70)
for kind, t, txt in events:
    txt = txt[:55] if txt else ''
    print('  %5.2fs  [%-3s] %s' % (t, kind, txt))

# 计算关键延迟
print()
print('=' * 70)
cuts = [e for e in events if e[0] == 'CUT']
fins = [e for e in events if e[0] == 'FIN']
print('CUT 次数: %d, FIN 次数: %d' % (len(cuts), len(fins)))
for c in cuts:
    ct = c[1]
    # 找这个 cut 之后最近的 FIN
    nxt = [f for f in fins if f[1] > ct]
    if nxt:
        print('  cut@%.2fs -> FIN@%.2fs  间隔 %.2fs（cut 到定稿）' % (ct, nxt[0][1], nxt[0][1]-ct))
