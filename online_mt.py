# -*- coding: utf-8 -*-
"""百度通用文本翻译（在线英译中）。

对齐手机端 OnlineTranslator.java 的实现：
- sign = MD5(appid + q + salt + secret)，UTF-8，POST 表单
- 本地限速：标准版 1100ms / 高级版 110ms，靠上一次请求时间戳控制
- 连续失败 3 次熔断 30 秒，期间直接返回 None 走本地兜底
- 响应体读完再关（keep-alive 复用连接）
- 任何异常/限速/熔断都返回 None，由上层回退本地 Marian

密钥从 config.json 读，绝不硬编码。
"""

import hashlib
import time
import urllib.parse
import urllib.request

ENDPOINT = 'https://fanyi-api.baidu.com/api/trans/vip/translate'
MAX_QUERY_CHARS = 1000
MAX_RESPONSE_BYTES = 1024 * 1024

# 百度是国内服务，绝不该走系统代理；显式空 ProxyHandler 兜底，防代理环境变量干扰
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# 通用文本翻译：标准版 QPS=1，高级版 QPS=10
PLAN_INTERVAL_MS = {
    'standard': 1100,
    'advanced': 110,
}


class OnlineTranslator(object):
    def __init__(self, appid='', secret='', plan='standard', timeout_ms=3000,
                 breaker_failures=3, breaker_cooldown_s=30):
        self.appid = (appid or '').strip()
        self.secret = (secret or '').strip()
        self.plan = plan if plan in PLAN_INTERVAL_MS else 'standard'
        self.min_interval_ms = PLAN_INTERVAL_MS[self.plan]
        self.timeout_ms = max(1000, int(timeout_ms or 3000))
        self.breaker_failures = max(1, int(breaker_failures or 3))
        self.breaker_cooldown_s = max(1, int(breaker_cooldown_s or 30))

        self._last_request_ms = 0.0
        self._last_salt = 0
        self._failures = 0
        self._breaker_until = 0.0

    # ------------------------------------------------------------------
    def configured(self):
        return bool(self.appid and self.secret)

    def _open_circuit(self):
        return time.time() < self._breaker_until

    def _next_salt(self):
        candidate = int(time.time() * 1000)
        if candidate <= self._last_salt:
            candidate = self._last_salt + 1
        self._last_salt = candidate
        return str(candidate)

    @staticmethod
    def _md5(value):
        return hashlib.md5(value.encode('utf-8')).hexdigest()

    # ------------------------------------------------------------------
    def translate(self, text):
        """返回中文译文；限速/熔断/失败/未配置都返回 None，交给上层兜底。"""
        if not self.configured() or not text:
            return None
        q = text.strip()
        if not q:
            return ''
        if len(q) > MAX_QUERY_CHARS:
            return None

        if self._open_circuit():
            return None

        now_ms = time.time() * 1000.0
        if self._last_request_ms and now_ms - self._last_request_ms < self.min_interval_ms:
            # 本地限速：这次直接跳过，用本地模型兜底
            return None
        self._last_request_ms = now_ms

        salt = self._next_salt()
        sign = self._md5(self.appid + q + salt + self.secret)
        body = 'q=%s&from=en&to=zh&appid=%s&salt=%s&sign=%s' % (
            urllib.parse.quote(q, safe=''),
            urllib.parse.quote(self.appid, safe=''),
            urllib.parse.quote(salt, safe=''),
            urllib.parse.quote(sign, safe=''),
        )
        data = body.encode('utf-8')

        raw = None
        last_exc = None
        # 实测到 fanyi-api 的 TLS 会被偶发掐断（约 5-10%），表现为
        # SSL: UNEXPECTED_EOF_WHILE_READING。单次失败重试 2 次（间隔 120ms），
        # 失败率可降到千分之一以下；连续失败仍计入熔断。
        for attempt in range(3):
            try:
                req = urllib.request.Request(
                    ENDPOINT, data=data, method='POST',
                    headers={
                        'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
                        'Accept': 'application/json',
                    })
                with _OPENER.open(req, timeout=self.timeout_ms / 1000.0) as resp:
                    raw = resp.read(MAX_RESPONSE_BYTES + 1)
                break
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt < 2:
                    time.sleep(0.12)
        if raw is None:
            print('[mt] 百度请求失败(重试2次仍失败): %s' % last_exc, flush=True)
            self._on_failure()
            return None
        if len(raw) > MAX_RESPONSE_BYTES:
            self._on_failure()
            return None

        result = self._parse(raw.decode('utf-8', 'replace'))
        if result is None:
            self._on_failure()
            return None
        self._on_success()
        return result

    # ------------------------------------------------------------------
    def _on_success(self):
        self._failures = 0

    def _on_failure(self):
        self._failures += 1
        if self._failures >= self.breaker_failures:
            self._breaker_until = time.time() + self.breaker_cooldown_s
            self._failures = 0

    @staticmethod
    def _parse(json_text):
        import json

        try:
            obj = json.loads(json_text)
        except Exception:
            return None
        if not isinstance(obj, dict):
            return None
        err = obj.get('error_code')
        if err is not None:
            # 把百度的真实错误码打出来：余额不足(54004)、欠费(54003)、QPS(54008) 都是静默变差的元凶
            print('[mt] 百度返回错误 error_code=%s err_msg=%s'
                  % (err, obj.get('error_msg')), flush=True)
            return None
        results = obj.get('trans_result')
        if not isinstance(results, list) or not results:
            return None
        parts = []
        for row in results:
            if not isinstance(row, dict):
                return None
            dst = row.get('dst')
            if not isinstance(dst, str) or not dst.strip():
                return None
            parts.append(dst)
        text = '\n'.join(parts).strip()
        return text or None
