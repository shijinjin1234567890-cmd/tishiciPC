# -*- coding: utf-8 -*-
"""本地语音识别：faster-whisper（CTranslate2 推理，CPU int8）。

重点在**过滤幻觉**：Whisper 在静音、音乐、噪声上不会老实输出空，而是编一句
听起来很合理的英文（"you"、"Thank you."、甚至整段虚构内容），翻成中文就成了
"跟视频毫无关系"的字幕。这里用 no_speech_prob / avg_logprob / compression_ratio
三个置信度指标把它挡掉。
"""

import re

# whisper 在静音/音乐上最常吐的几句话
_JUNK = {
    'thank you', 'thanks for watching', 'thank you for watching',
    'please subscribe', 'subscribe', 'you', 'bye', 'so', 'okay', 'yeah',
    'subtitles by the amara.org community', 'subtitles by',
    'www.youtube.com', 'amara.org community',
}


class Transcriber(object):
    def __init__(self, model_size='small', language='en', cpu_threads=8,
                 no_speech_thr=0.60, logprob_thr=-0.55, cr_thr=2.40):
        self.model_size = model_size
        self.language = language if language and language != 'auto' else None
        self.cpu_threads = cpu_threads
        self.no_speech_thr = no_speech_thr
        self.logprob_thr = logprob_thr
        self.cr_thr = cr_thr
        self._model = None
        self.last = {}

    def load(self):
        from faster_whisper import WhisperModel

        self._model = WhisperModel(
            self.model_size,
            device='cpu',
            compute_type='int8',
            cpu_threads=self.cpu_threads,
            num_workers=1,
        )
        return self

    # ------------------------------------------------------------------
    def transcribe(self, audio):
        """只要文本，兼容旧调用。"""
        return self.transcribe_detail(audio)['text']

    def transcribe_detail(self, audio):
        """返回文本、语言判定、以及每段被丢弃的原因（调试用）。"""
        if self._model is None:
            raise RuntimeError('模型尚未加载')
        seconds = len(audio) / 16000.0
        segments, info = self._model.transcribe(
            audio,
            language=self.language,
            beam_size=1,
            best_of=1,
            temperature=0.0,
            vad_filter=False,
            condition_on_previous_text=False,
            without_timestamps=True,
            no_speech_threshold=self.no_speech_thr,
            log_prob_threshold=self.logprob_thr,
            compression_ratio_threshold=self.cr_thr,
        )

        keep, dropped, detail = [], [], []
        for seg in segments:
            raw = (seg.text or '').strip()
            reason = self._reject(raw, seg)
            item = {
                'text': raw,
                'no_speech': round(float(getattr(seg, 'no_speech_prob', 0) or 0), 2),
                'logprob': round(float(getattr(seg, 'avg_logprob', 0) or 0), 2),
                'cr': round(float(getattr(seg, 'compression_ratio', 0) or 0), 2),
                'reason': reason,
            }
            detail.append(item)
            if reason:
                dropped.append((reason, raw))
            else:
                keep.append(raw)

        text = self._clean(' '.join(keep), seconds)
        if not text and keep:
            dropped.append(('clean', ' '.join(keep)))

        self.last = {
            'text': text,
            'seconds': round(seconds, 2),
            'lang': info.language,
            'lang_prob': round(float(info.language_probability or 0), 2),
            'dropped': dropped,
            'segments': detail,
        }
        return self.last

    # ------------------------------------------------------------------
    def _reject(self, text, seg):
        """返回丢弃原因，None 表示保留。"""
        if not text:
            return 'empty'
        body = re.sub(r'[^\w\s]', '', text).strip().lower()
        words = text.split()
        no_speech = float(getattr(seg, 'no_speech_prob', 0) or 0)
        logprob = float(getattr(seg, 'avg_logprob', 0) or 0)
        cr = float(getattr(seg, 'compression_ratio', 0) or 0)

        # 1) 模型自己认为"这段不是人说话"，且置信度也低 —— 静音/音乐的典型特征
        if no_speech > self.no_speech_thr and logprob < self.logprob_thr:
            return 'no_speech'
        # 2) 置信度太低，基本是瞎猜
        if logprob < -1.10:
            return 'low_logprob'
        # 3) 压缩比高 = 在复读，whisper 卡壳的典型表现
        if cr > self.cr_thr:
            return 'repeat'
        # 4) 常见幻觉固定句
        if body in _JUNK:
            return 'junk'
        # 5) 一两个词 + 模型觉得不太像人声，风险太高
        if len(words) <= 2 and no_speech > 0.40:
            return 'short_unsure'
        # 6) 同一个词反复
        if len(words) >= 4 and len(set(w.lower() for w in words)) <= 2:
            return 'loop'
        # 7) 没有任何字母（纯符号/数字）
        if not re.search(r'[A-Za-z\u4e00-\u9fff]', text):
            return 'no_letters'
        return None

    @staticmethod
    def _clean(text, seconds):
        if not text:
            return ''
        text = re.sub(r'\s+', ' ', text).strip()
        low = text.lower().strip(' .!?')
        if low in {j.strip(' .!?') for j in _JUNK} and seconds < 1.6:
            return ''
        # 去掉重复的尾句（whisper 偶尔循环）
        words = text.split()
        if len(words) >= 6 and len(words) % 2 == 0:
            half = len(words) // 2
            if words[:half] == words[half:]:
                text = ' '.join(words[:half])
        return text
