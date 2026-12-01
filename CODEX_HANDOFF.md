# 给 Codex 的完整交接说明（最终版）

> 项目目录：`C:\Users\13704\WorkBuddy\2026-11-08-15-48-15\pc-livesub`
> 运行环境：目录自带 `.venv`（Windows，Python），启动 `run.bat`（DEBUG_AUDIO=1 已开）。
> 用户核心诉求：**说话过程中中文就跟着出**（不是"说完一句等 1 秒"），且不能有残句/漏字。

---

## 一、当前最终架构（2026-11-30）

```
capture（WASAPI 环回，100ms/块）
   └─> on_frames
         ├─ 流式模式：st.feed(音频) → 百度长连接 WebSocket
         │     ├─ MID_TEXT（中间结果）→ set_en 实时英文
         │     │      └─ 去抖后 → 增量翻译（粗翻，边说边出中文）
         │     └─ 本地 VAD 检测 520ms 停顿 → st.cut() 主动断句
         │            └─ 百度立即出 FIN_TEXT → 精翻覆盖中文
         └─ 非流式（回退）：本地 VAD 断句 → faster-whisper → Marian
```

**核心机制（关键创新）**：本地 VAD 检测到「明显停顿（520ms 静音）」就主动发 FINISH 强制百度立即出这句结果，**不依赖百度服务端自己的钝 VAD 断句**。

---

## 二、关键技术结论（都实测过，别重走弯路）

### 1. 百度 qianfan-asr-v1 的断句很"钝"

- FIN_TEXT 靠服务端静音检测断句，**连续说话（新闻/讲座）时迟迟不断句**，整段累积，直到音频结束才出结果（"关了视频才翻译"的根因）。
- MID_TEXT 在连续说话时是**全文累积**（从开头到当前），不是一句一句。所以"用 MID_TEXT 做增量翻译"在连续语音场景下不成立。
- 但**真实对话有停顿**，百度会在停顿处正常断句。用户实测出现的 `We're.` `Is.` 残句，说明百度在词间小停顿也断句了（断太碎）。

### 2. 因此必须本地主动断句（cut）

- 给 StreamASR 加了 `cut()`：发 FINISH 强制百度立即出 FIN_TEXT，然后 `_on_close` 自动重建连接继续下一句。
- **实测**：主动 cut 后 FIN_TEXT 仅 0.2-0.4s 返回（对比不 cut 要等音频全放完）。
- 正常关闭日志（code 1000）已静音，别当错误。

### 3. VAD 阈值的权衡（本次调的重点）

- 之前 `silence_ms=280` 太激进，把词间停顿切成 `We're.` `Is.` 残句。
- 已调到 `silence_ms=520`（vad.py），实测切出的句子变完整（3 句完整句 vs 之前 5 句碎片）。
- 代价：断句点延后约 200ms，中文稍慢但更整。这是天然权衡。

### 4. SoundcardRuntimeWarning: data discontinuity（独立问题）

- 来源：WASAPI `AUDCLNT_BUFFERFLAGS_DATA_DISCONTINUITY`，采集线程没及时取走数据导致缓冲区溢出丢帧。
- 根因：blocksize 30ms 太小，record 调用太频繁，被翻译/ASR 线程抢占导致溢出。
- 已修：`capture.py` 的 `FRAME_MS` 30→100ms，降低调用频率。
- 影响：discontinuity 时 soundcard 会把该块清零（变成一小段静音），若长度接近 VAD 阈值会误断句。所以这个和 VAD 切句问题**会相互影响**。

---

## 三、鉴权（踩过的坑）

- ASR access_token 放 **URL 参数** `?access_token=xxx`，不能放 Bearer header（否则报 217 IAM auth error）。
- token 用 AK/SK 现换（`_fetch_token`），有效期约 30 天。
- ASR 的 AK/SK 与翻译的 appid/secret 是**两套独立体系**，都在 config.json。

---

## 四、密钥（config.json 已填好）

```json
{
  "baidu": { "appid": "<BAIDU_APPID>", "secret": "<BAIDU_SECRET>", "plan": "advanced" },
  "asr_online": { "api_key": "<QIANFAN_API_KEY>", "secret_key": "<QIANFAN_SECRET_KEY>" }
}
```

`asr_online.api_key` 非空即走流式识别。

---

## 五、关键文件与改动点

| 文件 | 关键内容 |
|---|---|
| `main.py` | `on_frames`（流式喂音频+本地VAD cut）、`boot()`（流式分支，on_mid/on_final 回调 + 增量翻译去抖）、`translator_worker` |
| `stream_asr.py` | `StreamASR`（长连接 + `cut()` 主动断句 + `_spawn()` 自动重连 + 正常关闭静音）、`recognize_once()`（逐句模式，已弃用但保留） |
| `vad.py` | `silence_ms=520`（从 280 调长，合并残句） |
| `capture.py` | `FRAME_MS=100`（从 30 调大，减少 discontinuity） |
| `online_mt.py` | 百度翻译，MD5 签名 + 限速 + 熔断 |
| `test_cut.py` / `test_final.py` | 核心验证脚本（长连接+cut+增量翻译闭环） |

---

## 六、给 Codex 的排查建议

1. **先让用户跑 run.bat，看 `[timing]` 日志**，区分是 ASR 慢还是翻译慢、是否有大量残句。
2. **残句多** → 继续调长 `vad.py` 的 `silence_ms`（520→650）。
3. **中文太慢** → 调短 `silence_ms`（520→450），或调 `max_utt_s`。
4. **discontinuity 频繁** → 继续调大 `capture.py` 的 `FRAME_MS`（100→150），或改用 WASAPI exclusive 模式。
5. **增量翻译（★）不触发** → 检查 `main.py` 里 `maybe_translate_mid` 的 `stable`/`min_interval` 阈值，当前 0.35s/1.0s。
