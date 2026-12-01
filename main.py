# -*- coding: utf-8 -*-
"""译声 · 实时中英字幕（Windows 桌面版）

抓系统正在播放的声音 -> 本地 Whisper 出英文 -> 本地模型翻中文 -> 置顶字幕条。

用法:
    run.bat                 正常启动
    python main.py --devices      列出音频设备，排查抓不到声音
    python main.py --list-models  说明可选模型
    python main.py --wav a.wav    离线转写一个 wav 文件（验证用）
"""

import argparse
import json
import os
import queue
import sys
import threading
import time
import wave

import numpy as np

BASE = os.path.dirname(os.path.abspath(__file__))

# 国内直连 huggingface.co 通常超时，默认走镜像；有梯子可删掉这行或改回官方
os.environ.setdefault('HF_ENDPOINT', 'https://hf-mirror.com')
os.environ.setdefault('HF_HUB_DISABLE_SYMLINKS_WARNING', '1')

CONFIG = {
    'model_size': 'tiny',       # tiny / base / small / medium，越大越准越慢
    'model_dir': 'models/faster-whisper-tiny',   # 本地模型目录，存在就优先用
    'mt_model': 'Helsinki-NLP/opus-mt-en-zh',
    'mt_dir': 'models/opus-mt-en-zh',
    'mt_beams': 2,
    'mt_threads': 4,
    'language': 'en',            # 识别语言，auto 为自动
    'cpu_threads': 8,
    'show_en': True,
    'zh_size': 30,
    'height': 118,   # 最小高度；内容多了窗口会自己长高
    'bottom_margin': 56,
    'text_width': 68,
    # 百度在线翻译（可选）：不填则只用本地 Marian 兜底
    'baidu': {
        'appid': '',
        'secret': '',
        'plan': 'standard',   # standard=标准版(1 QPS) / advanced=高级版(10 QPS)
    },
    # 百度实时语音识别大模型（流式 ASR，可选）：
    # 填了 api_key 就走云端流式识别（边说边出字，延迟 <1s），
    # 否则回退到本地 faster-whisper（等整句说完才识别，延迟 2s+）。
    # 注意：这里的 api_key 是「百度智能云/千帆」的 API Key，
    # 与上面翻译用的 fanyi-api appid/secret 是两套体系，需单独开通。
    'asr_online': {
        'api_key': '',
    },
}


def resolve_models(cfg):
    """本地模型目录完整就用本地，否则回落到在线模型名。"""
    asr_dir = os.path.join(BASE, cfg.get('model_dir') or '')
    asr_ref = cfg['model_size']
    if os.path.isdir(asr_dir) and os.path.exists(os.path.join(asr_dir, 'model.bin')) \
            and os.path.exists(os.path.join(asr_dir, 'config.json')):
        asr_ref = asr_dir

    mt_dir = os.path.join(BASE, cfg.get('mt_dir') or '')
    mt_ref = cfg['mt_model']
    if os.path.isdir(mt_dir) and os.path.exists(os.path.join(mt_dir, 'config.json')) \
            and os.path.exists(os.path.join(mt_dir, 'pytorch_model.bin')):
        mt_ref = mt_dir
    return asr_ref, mt_ref


def build_online_translator(cfg):
    """按 config.json 里的 baidu 段构建在线翻译器；未配置密钥返回 None。"""
    baidu = cfg.get('baidu') or {}
    appid = (baidu.get('appid') or '').strip()
    secret = (baidu.get('secret') or '').strip()
    if not appid or not secret:
        return None
    from online_mt import OnlineTranslator

    return OnlineTranslator(
        appid=appid,
        secret=secret,
        plan=baidu.get('plan', 'standard'),
        timeout_ms=int(baidu.get('timeout_ms', 3000) or 3000),
    )


def load_config():
    cfg = dict(CONFIG)
    path = os.path.join(BASE, 'config.json')
    if os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8') as fh:
                cfg.update(json.load(fh) or {})
        except Exception as exc:  # noqa: BLE001
            print('[warn] config.json 读取失败: %s' % exc)
    return cfg


# ----------------------------------------------------------------------
class ConsoleSink(object):
    """无界面模式：把字幕打到控制台，用于自测和排查。"""

    def __init__(self):
        self._last = ''

    def set_status(self, text):
        if text != self._last:
            self._last = text
            print('[状态] %s' % text, flush=True)

    def set_level(self, level):
        pass

    def push(self, zh, en):
        print('\n>> %s\n   %s' % (zh, en), flush=True)

    def set_zh(self, zh):
        print('   ZH: %s' % zh, flush=True)

    def set_en(self, en):
        print('   EN: %s' % en, flush=True)

    def log(self, text):
        print(text, flush=True)


def run_wav(path, cfg):
    from asr import Transcriber
    from mt import Translator

    with wave.open(path, 'rb') as fh:
        ch, sw, sr = fh.getnchannels(), fh.getsampwidth(), fh.getframerate()
        raw = fh.readframes(fh.getnframes())
    if sw != 2:
        raise SystemExit('只支持 16bit wav')
    pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        pcm = pcm.reshape(-1, ch).mean(axis=1)
    if sr != 16000:
        n = int(len(pcm) * 16000 / sr)
        pcm = np.interp(
            np.linspace(0, len(pcm) - 1, n), np.arange(len(pcm)), pcm
        ).astype(np.float32)

    print('加载识别模型 %s ...' % cfg['model_size'])
    asr_ref, mt_ref = resolve_models(cfg)
    asr = Transcriber(asr_ref, cfg['language'], cfg['cpu_threads']).load()
    print('加载翻译模型 ...')
    tr = Translator(mt_ref, num_beams=int(cfg.get('mt_beams', 2)),
                    cpu_threads=int(cfg.get('mt_threads', 4))).load()
    t0 = time.time()
    en = asr.transcribe(pcm)
    t1 = time.time()
    zh = tr.translate(en) if en else ''
    t2 = time.time()
    print('\nEN: %s' % en)
    print('ZH: %s' % zh)
    print('\n耗时: 识别 %.2fs / 翻译 %.2fs' % (t1 - t0, t2 - t1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--devices', action='store_true')
    ap.add_argument('--wav', type=str, default='')
    ap.add_argument('--model', type=str, default='')
    ap.add_argument('--no-translate', action='store_true')
    ap.add_argument('--console', action='store_true', help='不开字幕窗，直接打印到控制台')
    args = ap.parse_args()
    cfg = load_config()
    if args.model:
        cfg['model_size'] = args.model

    if args.devices:
        from capture import list_loopbacks

        for line in list_loopbacks():
            print(line)
        return
    if args.wav:
        run_wav(args.wav, cfg)
        return

    from asr import Transcriber
    from capture import SILENCE_RMS, LoopbackCapture, list_loopbacks, _short
    from mt import Translator
    from vad import Segmenter

    utterance_q = queue.Queue(maxsize=8)
    translate_q = queue.Queue(maxsize=16)

    # MID 增量翻译的「单槽位」：只保留最新一版中间态，新的覆盖旧的，
    # 绝不排队堆积。set() 覆盖，get() 取走并清空（返回 (seq, en, t) 或 (None,None,None)）。
    mid_slot = {'seq': None, 'en': '', 't': 0.0}
    mid_lock = threading.Lock()

    def mid_set(seq, en, t):
        with mid_lock:
            mid_slot['seq'] = seq
            mid_slot['en'] = en
            mid_slot['t'] = t

    def mid_get():
        with mid_lock:
            seq, en, t = mid_slot['seq'], mid_slot['en'], mid_slot['t']
            mid_slot['seq'] = None
            mid_slot['en'] = ''
            return seq, en, t

    ui = ConsoleSink()
    if not args.console:
        from overlay import Overlay

        ui = Overlay(cfg)
    segmenter = Segmenter()
    state = {'ready': False, 'asr': None, 'mt': None, 'fail': '',
             'seg': segmenter, 'device': '', 'cap': None, 'busy': False,
             'last_seq': 0, 'stream': None, 'streaming': False}

    # 是否走云端流式识别：config.json 里 asr_online.api_key 非空即启用
    asr_cfg = cfg.get('asr_online') or {}
    asr_key = (asr_cfg.get('api_key') or '').strip()
    asr_sk = (asr_cfg.get('secret_key') or '').strip()
    streaming = bool(asr_key)

    def idle_status():
        dev = state.get('device') or ''
        return ('聆听中 · ' + _short(dev)) if dev else '聆听中'

    def translator_worker():
        """独立翻译线程：增量优先（先上屏、后修正）。

        核心原则（实时字幕场景）：用户更在意「中文跟着说话走」，而不是「每句
        都翻得精准」。所以——
        - MID 增量翻译优先：一有新的中间态就立刻翻、立刻上屏，绝不排队等定稿；
        - FIN 定稿只做「修正/覆盖」：空闲时才处理定稿队列，翻译完原地覆盖当前句。

        用 last_seq 递增序号做乱序保护：序号小的旧结果直接丢弃，不覆盖新结果。
        """
        while not state['ready']:
            time.sleep(0.15)
        while True:
            # 优先看有没有新的增量中间态（有就立刻翻、立刻上屏）
            seq, en, t_mid = mid_get()
            if seq is not None and state['mt'] is not None:
                try:
                    zh = state['mt'].translate(en)
                except Exception as exc:  # noqa: BLE001
                    zh = ''
                    ui.log('[mt] 失败: %s' % exc)
                # 翻译期间可能又来了更新的增量/定稿，只有仍是最新才上屏
                if seq >= state['last_seq']:
                    state['last_seq'] = seq
                    ui.set_zh(zh or '（翻译失败）')
                    if debug_audio:
                        ui.log('[timing] 翻译[增量] %.2fs | %s'
                               % (time.time() - t_mid, zh[:40]))
                continue
            # 没有新中间态：处理 FIN 定稿队列（修正/覆盖）
            try:
                item = translate_q.get(timeout=0.05)
            except Exception:  # noqa: BLE001
                continue
            if item is None:
                return
            seq, en, t_final, is_final = item
            if state['mt'] is None:
                continue
            try:
                zh = state['mt'].translate(en)
            except Exception as exc:  # noqa: BLE001
                zh = ''
                ui.log('[mt] 失败: %s' % exc)
            if seq >= state['last_seq']:
                state['last_seq'] = seq
                ui.set_zh(zh or '（翻译失败）')
                if debug_audio:
                    ui.log('[timing] 翻译[定稿] %.2fs | %s'
                           % (time.time() - t_final, zh[:40]))

    def worker():
        # 流式模式下本地 worker 不工作（识别走云端），直接退出
        if streaming:
            return
        while state['asr'] is None or not state['ready']:
            time.sleep(0.15)
        if debug_audio:
            print('[worker] 线程已就绪', flush=True)
        while True:
            try:
                audio = utterance_q.get()
            except Exception:  # noqa: BLE001
                continue
            if audio is None:
                return
            # 语速快时句子会积压：把积压的多句合并成一段一起识别，
            # 利用 whisper 批处理的效率优势，既不漏内容、又不滞后堆积。
            merged = [audio]
            while True:
                try:
                    nxt = utterance_q.get_nowait()
                except Exception:  # noqa: BLE001
                    break
                if nxt is None:
                    return
                merged.append(nxt)
            if len(merged) > 1:
                audio = np.concatenate(merged).astype(np.float32)
            if debug_audio:
                print('[worker] 取到音频 %.2fs（合并 %d 段）'
                      % (len(audio) / 16000.0, len(merged)), flush=True)
            state['busy'] = True
            ui.set_status('识别中…')
            t_asr = time.time()
            try:
                detail = state['asr'].transcribe_detail(audio)
            except Exception as exc:  # noqa: BLE001
                ui.log('[asr] 失败: %s' % exc)
                state['busy'] = False
                ui.set_status('识别出错')
                continue
            en = detail['text']
            if debug_audio:
                print('[worker] 段数=%d 文本=%r 段详情=%s'
                      % (len(detail.get('segments') or []), en[:40],
                         [(d['text'][:18], d['no_speech'], d['logprob'], d['cr'], d['reason'])
                          for d in (detail.get('segments') or [])]), flush=True)
            if debug_audio and detail['dropped']:
                for reason, raw in detail['dropped']:
                    ui.log('[drop:%s] %r' % (reason, raw[:70]))
            if not en:
                state['busy'] = False
                ui.set_status(idle_status())
                continue
            # 英文立刻上屏（中文位置留空，等翻译线程补）；绝不在这里等翻译。
            ui.push('', en)
            if state['mt'] is not None:
                state['last_seq'] += 1
                try:
                    translate_q.put((state['last_seq'], en, time.time(), True))
                except Exception:  # noqa: BLE001
                    pass
            elif not args.no_translate:
                ui.set_zh('（翻译不可用）')
            if debug_audio:
                ui.log('[timing] asr=%.2fs | %s'
                       % (time.time() - t_asr, en[:50]))
            state['busy'] = False
            ui.set_status(idle_status())

    debug_audio = os.environ.get('DEBUG_AUDIO') == '1'
    dbg = {'n': 0, 'peak': 0.0, 'utts': 0}

    def monitor():
        """实时显示音量条；长时间没声音就明说"没抓到声音"，而不是假装在听。"""
        while not state['ready']:
            time.sleep(0.2)
        last_sound = time.time()
        warned = False
        while True:
            time.sleep(0.2)
            cap = state.get('cap')
            peak = 0.0
            if cap is not None:
                try:
                    peak = max([w.rms for w in cap._workers.values()] or [0.0])
                except Exception:  # noqa: BLE001
                    peak = 0.0
            ui.set_level(peak if peak >= SILENCE_RMS else 0.0)
            if peak >= SILENCE_RMS:
                last_sound = time.time()
                warned = False
            if state['busy']:
                continue
            if time.time() - last_sound > 8.0:
                if not warned:
                    warned = True
                    ui.log('[audio] 已 8 秒没听到任何声音：确认视频在播放、系统音量不为 0、'
                           '声音没有走蓝牙耳机')
                ui.set_status('没听到声音 · 检查播放器与音量')
            else:
                ui.set_status(idle_status())

    def on_frames(pcm):
        if not state['ready']:
            return
        # 流式模式：音频直接喂给云端长连接。断句节奏靠本地 VAD 掌控：
        # 检测到「明显停顿」（520ms 静音）就主动 cut，强制百度立即出这句结果。
        # 这样中文在停顿后立刻跟上，又不会把词间短暂停顿切成残句。
        if state['streaming']:
            st = state.get('stream')
            if st is not None:
                try:
                    pcm16 = np.clip(np.asarray(pcm, dtype=np.float32), -1.0, 1.0)
                    st.feed((pcm16 * 32767.0).astype(np.int16).tobytes())
                except Exception:  # noqa: BLE001
                    pass
            # 本地 VAD 切出一句 = 检测到 520ms 静音停顿 → 主动断句
            if segmenter.push(pcm):
                try:
                    st.cut()
                except Exception:  # noqa: BLE001
                    pass
            return
        if debug_audio:
            dbg['n'] += 1
            dbg['peak'] = max(dbg['peak'], float(np.max(np.abs(pcm))))
            if dbg['n'] % 66 == 0:  # 约 2 秒一次
                print('[dbg] chunk=%d 峰值=%.3f 句子=%d'
                      % (dbg['n'], dbg['peak'], dbg['utts']), flush=True)
        for utter in segmenter.push(pcm):
            dbg['utts'] += 1
            if utterance_q.full():
                try:
                    utterance_q.get_nowait()
                except Exception:  # noqa: BLE001
                    pass
            utterance_q.put(utter)

    def boot():
        # 提前解析模型引用，翻译模型初始化不依赖本地识别分支
        asr_ref, mt_ref = resolve_models(cfg)
        # 流式模式：长连接喂音频，MID_TEXT 做「增量翻译」边说边出中文，
        # 本地 VAD 检测到停顿就主动断句，FIN_TEXT 定稿时精翻覆盖。
        if streaming:
            from stream_asr import StreamASR

            ui.set_status('连接云端识别…')

            # --- 增量翻译 ---
            # 百度 MID_TEXT 平均约 1.7s 才更新一次（服务端节奏），频率天然稀疏，
            # 所以不需要再加去抖/节流：每次 MID 更新且文本变长，就翻一次。
            # 这样说话过程中（约 1.7s 后）中文就开始出现，句尾再靠 FIN 精翻定稿。
            mid_state = {'translated_text': ''}

            def maybe_translate_mid(text):
                text = (text or '').strip()
                if not text or state['mt'] is None or args.no_translate:
                    return
                if text == mid_state['translated_text']:
                    return
                # 碎片门槛：太短的中间态（<2 个单词 或 <6 个字符）不单独翻译，
                # 避免 "ah." "I mean." "Yeah." 这种单词级碎片刷屏、浪费调用。
                # 等它长成完整片段再翻；定稿（FIN）不受此限，照样兜底不漏内容。
                if len(text) < 6 or len(text.split()) < 2:
                    return
                mid_state['translated_text'] = text
                state['last_seq'] += 1
                ui.push('', text)
                # 写入单槽位：新的一版覆盖旧的，翻译线程只翻最新一版，绝不排队
                mid_set(state['last_seq'], text, time.time())
                if debug_audio:
                    ui.log('[timing] MID 增量翻译触发 | %s' % text[:50])

            def on_mid(text):
                if text:
                    ui.set_en(text)
                maybe_translate_mid(text)

            def on_final(text):
                text = (text or '').strip()
                if not text:
                    return
                t_final = time.time()
                ui.push('', text)
                mid_state['translated_text'] = ''
                if debug_audio:
                    ui.log('[timing] FIN_TEXT 定稿 %s' % text[:60])
                if state['mt'] is not None and not args.no_translate:
                    state['last_seq'] += 1
                    try:
                        translate_q.put((state['last_seq'], text, t_final, True))
                    except Exception:  # noqa: BLE001
                        pass

            def on_err(msg):
                ui.log('[asr] %s' % msg)

            try:
                st = StreamASR(asr_key, secret_key=asr_sk,
                               on_mid=on_mid, on_final=on_final,
                               on_error=on_err)
                st.start()
                state['stream'] = st
                state['streaming'] = True
                ui.log('[asr] 云端流式识别已启用（边说边出英文 + 中间结果增量翻译）')
            except Exception as exc:  # noqa: BLE001
                ui.log('[fatal] 流式识别启动失败，回退本地: %s' % exc)
                state['streaming'] = False

        if not state['streaming']:
            ui.set_status('加载识别模型…')
            try:
                state['asr'] = Transcriber(
                    asr_ref, cfg['language'], cfg['cpu_threads']
                ).load()
                ui.set_status('预热识别…')
                state['asr'].transcribe(np.zeros(1600, dtype=np.float32))
            except Exception as exc:  # noqa: BLE001
                state['fail'] = '识别模型加载失败: %s' % exc
                ui.log('[fatal] ' + state['fail'])
                ui.set_status('识别模型加载失败，见控制台')
                return

        if not args.no_translate:
            ui.set_status('加载翻译模型…')
            try:
                online = build_online_translator(cfg)
                state['mt'] = Translator(mt_ref, num_beams=int(cfg.get('mt_beams', 2)),
                                         cpu_threads=int(cfg.get('mt_threads', 4)),
                                         online=online).load()
                state['mt'].translate('Hello.')
                if online is not None and online.configured():
                    ui.log('[mt] 百度在线翻译已启用（%s）' % online.plan)
                else:
                    ui.log('[mt] 使用本地 Marian 翻译（未配置百度密钥）')
            except Exception as exc:  # noqa: BLE001
                ui.log('[warn] 翻译模型加载失败，只显示英文: %s' % exc)
                ui.set_status('仅英文模式')

        state['ready'] = True
        ui.set_status('连接系统声音…')

        def on_switch(name):
            # 换了一块声卡就重新开始分段，免得两句接在一起
            state['seg'].reset()
            state['device'] = name
            ui.set_status(idle_status())
            ui.log('[audio] 现在监听: %s' % name)

        cap = LoopbackCapture(on_frames, on_switch=on_switch)
        state['cap'] = cap
        cap.start()
        time.sleep(1.2)
        if not cap.device_name and cap.error:
            ui.log('[audio] ' + cap.error)
            ui.set_status('抓不到系统声音')
            print('[hint] 可用设备：')
            for line in list_loopbacks():
                print('  ' + line)
            return
        state['device'] = cap.device_name
        ui.set_status(idle_status())
        ui.log('[audio] 已接入: %s（共打开 %d 块声卡，自动跟随出声的那块）'
               % (cap.device_name, len(cap._workers)))
        for name in cap._workers:
            if name != cap.device_name:
                ui.log('       备选: %s' % name)

    threading.Thread(target=worker, name='pipeline', daemon=True).start()
    threading.Thread(target=translator_worker, name='translator', daemon=True).start()
    threading.Thread(target=monitor, name='monitor', daemon=True).start()
    if args.console:
        boot()
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            return
    ui.run(on_ready=boot)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
