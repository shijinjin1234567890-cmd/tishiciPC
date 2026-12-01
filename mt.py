# -*- coding: utf-8 -*-
"""英译中：百度在线翻译优先，本地 opus-mt（Marian，torch CPU）兜底。

- 在线翻译质量/速度明显优于本地 Marian，和手机端对齐；
- 未配置密钥、限速、熔断、网络失败时，自动回退本地 Marian；
- 兜底走 Helsinki-NLP opus-mt，transformers 5 已移除 translation pipeline，
  这里直接调模型。束宽 2：几十字的句子 0.2-0.3s。
"""

import os
import re
import time


class Translator(object):
    def __init__(self, model_ref='models/opus-mt-en-zh', num_beams=2, cpu_threads=4,
                 online=None):
        self.model_ref = model_ref
        self.num_beams = num_beams
        self.cpu_threads = max(1, int(cpu_threads or 4))
        self.online = online          # OnlineTranslator 实例（可选），在线优先
        self._last_online = None
        self._tok = None
        self._mdl = None

    def load(self):
        os.environ.setdefault('TRANSFORMERS_NO_ADVISORY_WARNINGS', '1')
        import torch
        from transformers import AutoModelForSeq2SeqLM, AutoTokenizer
        from transformers.utils import logging as hf_logging

        torch.set_num_threads(self.cpu_threads)
        hf_logging.set_verbosity_error()
        self._tok = AutoTokenizer.from_pretrained(self.model_ref)
        self._mdl = AutoModelForSeq2SeqLM.from_pretrained(self.model_ref)
        self._mdl.eval()
        return self

    def online_enabled(self):
        return self.online is not None and self.online.configured()

    # ------------------------------------------------------------------
    def translate(self, text, preview=False):
        if not text:
            return ''
        # 在线优先：命中限速/熔断/失败会返回 None，自动落到本地 Marian
        if self._last_online is not None and self._last_online[0] == text:
            return self._last_online[1]
        # 标准版每秒一次请求，留给完整定稿；中间稿用本地贪心解码。
        if preview and getattr(self.online, 'plan', None) == 'standard':
            return self._translate_local(text, num_beams=1)
        if self.online_enabled():
            zh = self.online.translate(text)
            if zh is not None:
                cleaned = self._clean(zh)
                if cleaned:
                    self._last_online = (text, cleaned)
                    return cleaned
            # 在线失败走兜底前打个点：线上不可用期间中文质量会明显变差，
            # 这个日志就是分辨「百度出问题」还是「本地模型差」的关键证据
            now = time.time()
            if now - getattr(self, '_last_fallback_log', 0.0) > 5.0:
                self._last_fallback_log = now
                print('[mt] 在线翻译不可用，本次走本地 Marian 兜底', flush=True)
        return self._translate_local(text, num_beams=1 if preview else self.num_beams)

    def _translate_local(self, text, num_beams=None):
        if self._mdl is None or not text:
            return ''
        try:
            batch = self._tok([text], return_tensors='pt', padding=True,
                              truncation=True, max_length=512)
            out = self._mdl.generate(
                **batch,
                max_length=256,
                num_beams=self.num_beams if num_beams is None else num_beams,
                no_repeat_ngram_size=3,
            )
            zh = self._tok.batch_decode(out, skip_special_tokens=True)[0]
        except Exception:  # noqa: BLE001
            return ''
        return self._clean(zh)

    @staticmethod
    def _clean(zh):
        zh = re.sub(r'\s+', ' ', (zh or '')).strip()
        # 只在汉字/中文标点之间去空格，保留英文人名中的空格
        cjk = '\u4e00-\u9fff\u3000-\u303f\uff00-\uffef'
        zh = re.sub(r'(?<=[' + cjk + r'])\s+(?=[' + cjk + r'])', '', zh)
        return zh.strip(' ,，')
