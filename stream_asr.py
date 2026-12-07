# -*- coding: utf-8 -*-
"""百度实时语音识别大模型（流式 ASR，WebSocket）。

两种用法：
1) 长连接流式（StreamASR）：一路音频持续喂，服务端实时返回 MID_TEXT / FIN_TEXT。
   适合"边说边出英文"，但 FIN_TEXT 依赖服务端静音断句，连续说话时迟迟不出最终句，
   中文翻译会卡住。
2) 逐句识别（recognize_once）：本地 VAD 已经切好一句，这里把这一句整段发过去，
   发完立刻 FINISH，服务端马上返回这句的 FIN_TEXT。断句由本地控制，翻译延迟最稳。

鉴权：百度智能云 / 千帆的 API Key（access_token 放 URL 参数）。
"""

import json
import threading
import time
import uuid
import urllib.parse
import urllib.request

try:
    import websocket  # websocket-client
except Exception:  # noqa: BLE001
    websocket = None

ADDR = 'aip.baidubce.com'
PATH = '/ws/2.0/speech/publiccloudspeech/v1/asr'
TOKEN_URL = 'https://aip.baidubce.com/oauth/2.0/token'
MODEL = 'qianfan-asr-v1'
SAMPLE_RATE = 16000
FRAME_MS = 80  # 每帧 80ms，落在官方建议的 20-200ms 区间


def _fetch_token(api_key, secret_key):
    """用 API Key + Secret Key 换取 access_token（有效期约 30 天）。"""
    data = urllib.parse.urlencode({
        'grant_type': 'client_credentials',
        'client_id': api_key,
        'client_secret': secret_key,
    }).encode()
    req = urllib.request.Request(TOKEN_URL, data=data, method='POST')
    with urllib.request.urlopen(req, timeout=20) as resp:
        obj = json.loads(resp.read().decode())
    token = obj.get('access_token')
    if not token:
        raise RuntimeError('换取 access_token 失败: %s' % obj)
    return token


def _make_uri(token):
    return 'wss://%s%s?sn=%s&access_token=%s' % (ADDR, PATH, str(uuid.uuid4()), token)


def recognize_once(api_key, secret_key=None, access_token=None,
                   pcm_bytes=b'', frame_ms=FRAME_MS, timeout_s=20.0):
    """把一段 16kHz 16bit PCM 整段识别，发完立刻 FINISH，同步返回最终文本。

    返回 (text, error)；失败时 text 为空字符串、error 为说明。
    """
    if websocket is None:
        return '', '缺少 websocket-client'
    if not access_token:
        access_token = _fetch_token(api_key, secret_key)

    result = {'text': '', 'error': ''}
    done = threading.Event()

    def on_open(ws):
        ws.send(json.dumps({'type': 'START', 'data': {
            'model': MODEL, 'format': 'pcm', 'sample': SAMPLE_RATE}}),
            websocket.ABNF.OPCODE_TEXT)

        # 整段音频分帧发出；发完即 FINISH 强制服务端出最终结果。
        # 这里不 sleep：补发场景官方明确"帧之间不需要 sleep"，越早发完越早出结果。
        frame_bytes = int(SAMPLE_RATE * 2 * frame_ms / 1000)
        for i in range(0, len(pcm_bytes), frame_bytes):
            ws.send(pcm_bytes[i:i + frame_bytes], websocket.ABNF.OPCODE_BINARY)
        ws.send(json.dumps({'type': 'FINISH'}), websocket.ABNF.OPCODE_TEXT)

    def on_message(ws, message):
        if not isinstance(message, str):
            return
        try:
            msg = json.loads(message)
        except Exception:  # noqa: BLE001
            return
        t = msg.get('type')
        if t == 'FIN_TEXT':
            if msg.get('err_no') not in (None, 0):
                result['error'] = msg.get('err_msg') or ('err_no=%s' % msg.get('err_no'))
            else:
                result['text'] = (msg.get('result') or '').strip()
            done.set()

    def on_error(ws, error):
        result['error'] = 'ws: %s' % error
        done.set()

    def on_close(ws, code, msg):
        done.set()

    ws = websocket.WebSocketApp(
        _make_uri(access_token),
        on_open=on_open, on_message=on_message,
        on_error=on_error, on_close=on_close)
    th = threading.Thread(target=ws.run_forever, name='asr-once', daemon=True)
    th.start()
    if not done.wait(timeout_s):
        try:
            ws.close()
        except Exception:  # noqa: BLE001
            pass
        return '', '识别超时'
    return result['text'], result['error']


class StreamASR(object):
    """长连接流式识别客户端：喂音频 → 回调中间/最终结果。"""

    def __init__(self, api_key, secret_key=None, access_token=None,
                 on_mid=None, on_final=None, on_error=None, frame_ms=FRAME_MS):
        if websocket is None:
            raise RuntimeError('缺少 websocket-client，请先 pip install websocket-client')
        self.api_key = (api_key or '').strip()
        self.secret_key = (secret_key or '').strip()
        self.on_mid = on_mid          # 回调(中间文本)
        self.on_final = on_final      # 回调(最终文本)
        self.on_error = on_error      # 回调(错误信息)
        self.frame_ms = frame_ms
        self.frame_bytes = int(SAMPLE_RATE * 2 * frame_ms / 1000)

        # 鉴权：优先用传入的 access_token；否则用 AK/SK 现换
        self._token = (access_token or '').strip()
        if not self._token and self.api_key and self.secret_key:
            self._token = _fetch_token(self.api_key, self.secret_key)

        self._ws = None
        self._send_thread = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._buf = b''
        self._last_mid = ''
        self._generation = 0          # 连接代数：每次重建 +1，用于丢弃旧连接的回调
        self._ws_ready = threading.Event()

    # ------------------------------------------------------------------
    def _uri(self):
        return _make_uri(self._token)

    def _headers(self):
        return []

    def start(self):
        """建立连接并启动音频发送线程（含自动重连）。"""
        self._stop.clear()
        self._spawn()

    def _spawn(self):
        """新建一个 WebSocket 连接。旧连接断句后会自行关闭，这里起新的。"""
        self._generation += 1
        gen = self._generation
        self._ws_ready.clear()
        ws = websocket.WebSocketApp(
            self._uri(),
            header=self._headers(),
            on_open=lambda w: self._on_open(w, gen),
            on_message=lambda w, m: self._on_message(w, m, gen),
            on_error=lambda w, e: self._on_error(w, e),
            on_close=lambda w, c, msg: self._on_close(w, c, msg, gen),
        )
        self._ws = ws
        threading.Thread(target=ws.run_forever,
                         kwargs={'ping_interval': 20, 'ping_timeout': 10},
                         name='stream-asr-ws-%d' % gen, daemon=True).start()

    def feed(self, pcm_bytes):
        """喂入一段 16kHz 16bit 单声道 PCM 字节。"""
        with self._lock:
            self._buf += pcm_bytes

    def cut(self):
        """主动断句：通知当前连接发 FINISH，服务端立即吐出这句的 FIN_TEXT，
        然后关闭连接。下一次 feed 会自动重建连接继续识别下一句。"""
        ws = self._ws
        if ws is None:
            return
        try:
            ws.send(json.dumps({'type': 'FINISH'}), websocket.ABNF.OPCODE_TEXT)
        except Exception:  # noqa: BLE001
            pass

    def stop(self):
        self._stop.set()

    # ------------------------------------------------------------------
    def _on_open(self, ws, gen):
        if gen != self._generation:
            return
        req = {'type': 'START',
               'data': {'model': MODEL, 'format': 'pcm', 'sample': SAMPLE_RATE}}
        ws.send(json.dumps(req), websocket.ABNF.OPCODE_TEXT)
        self._ws_ready.set()

        def run():
            # 环回采集：音频本身按真实时间到达，无需再"模拟麦克风"等节奏。
            # 有帧就立即发，没帧才短暂让出 CPU，把音频送达延迟压到最低。
            while not self._stop.is_set() and gen == self._generation:
                with self._lock:
                    if len(self._buf) >= self.frame_bytes:
                        chunk = self._buf[:self.frame_bytes]
                        self._buf = self._buf[self.frame_bytes:]
                    else:
                        chunk = b''
                if chunk:
                    try:
                        ws.send(chunk, websocket.ABNF.OPCODE_BINARY)
                    except Exception:  # noqa: BLE001
                        break
                    continue
                # 无数据可发时短暂让出，避免空转占满 CPU
                time.sleep(0.005)

        threading.Thread(target=run, name='stream-asr-send-%d' % gen, daemon=True).start()

    def _on_message(self, ws, message, gen):
        if gen != self._generation:
            return
        if not isinstance(message, str):
            return
        try:
            msg = json.loads(message)
        except Exception:  # noqa: BLE001
            return
        t = msg.get('type')
        result = msg.get('result') or ''
        if t == 'MID_TEXT':
            self._last_mid = result
            if self.on_mid:
                try:
                    self.on_mid(result)
                except Exception:  # noqa: BLE001
                    pass
        elif t == 'FIN_TEXT':
            if msg.get('err_no') not in (None, 0):
                if self.on_error:
                    try:
                        self.on_error(msg.get('err_msg') or ('err_no=%s' % msg.get('err_no')))
                    except Exception:  # noqa: BLE001
                        pass
                return
            if self.on_final:
                try:
                    self.on_final(result)
                except Exception:  # noqa: BLE001
                    pass

    def _on_error(self, ws, error):
        # 主动断句后服务端正常关闭（code 1000）会触发库层面的 on_error，
        # 这是预期行为，静音掉，别当错误报给上层。
        msg = str(error)
        if 'closed normally' in msg or '1000' in msg:
            return
        if self.on_error:
            try:
                self.on_error('ws: %s' % error)
            except Exception:  # noqa: BLE001
                pass

    def _on_close(self, ws, code, msg, gen):
        # 主动断句（cut）或服务端关闭后，若还没停止，就自动重建连接继续识别。
        if self._stop.is_set():
            return
        if gen != self._generation:
            return
        time.sleep(0.05)
        if not self._stop.is_set():
            self._spawn()
