# 译声 · 电脑版交接文档（HANDOFF）

> 本文档写给接手电脑版的下一个任务/协作者。
> 2026-11-29：用户反馈电脑版体验差（见「已知问题」），决定电脑版另开新任务重做/大修，
> 本目录作为交接起点。手机端（android-app/）不在本交接范围。

## 一、这是什么

Windows 系统声音实时中英字幕：WASAPI 环回抓声 → faster-whisper 英文识别 →
opus-mt 本地英译中 → Win32 置顶透明字幕条。详见 `README.md`（用户向文档，基本准确）。

## 二、怎么跑起来

- 运行环境：本目录自带 `.venv`（Windows，依赖已装好：faster-whisper、torch、transformers、pywin32…）
- 启动：`run.bat`（纯 ASCII，双击即可；桌面有快捷方式 `C:\Users\13704\Desktop\YishengPC.bat`）
- 纯英文模式：`run-en-only.bat`（不加载翻译模型，省内存）
- 体检：`doctor.bat`；自检：`.\.venv\Scripts\python.exe selftest.py`
- 模型在 `models/`（faster-whisper-small + opus-mt-en-zh），不用重下

## 三、用户实测反馈（2026-11-29，最重要）

1. **「英文不显示，翻译更慢」** —— 当天已修：
   - `main.py`：识别出英文立刻 `ui.push(text, en)` 上屏，译文出来再 `ui.set_zh(zh)` 补中文
   - `overlay.py` / ConsoleSink 增加 `set_zh` 通道
   - `mt.py`：`num_beams` 4→2，`cpu_threads` 默认 4
   - 修完用户未复测就决定转交了——**接手后请先实测验证这三处修复是否生效**
2. **翻译质量/速度整体不如手机端**（手机端=百度在线翻译+离线兜底，电脑端只有本地 Marian）
3. **bat 中文乱码**：cmd 按本地错误编码解析 → `run.bat` / `run-en-only.bat` 已改纯 ASCII，勿回退

### 云端流式 ASR 大改（2026-11-30，最终版）

用户接受了"换云端 ASR 突破 2-3s 延迟天花板"的大改方向，提供百度智能云 ASR 密钥。
演进过程中反复出现的问题与最终方案：

- **延迟天花板**：本地 faster-whisper 必须等整句说完才能识别，无法流式 → 换百度实时语音识别大模型
  `qianfan-asr-v1`（WebSocket，MID_TEXT 中间结果 + FIN_TEXT 最终结果）。
- **"关了视频才翻译"（最关键的坑）**：长连接流式模式下，百度服务端靠**静音检测**断句出 FIN_TEXT，
  连续说话（句间停顿 < 静音阈值）时 FIN_TEXT 迟迟不来，中文翻译卡住；直到音频结束（关视频）
  才返回整段结果。**这不是网络问题，是断句机制问题。**
- **走过的弯路（记录，避免重蹈）**：
  1. "逐句 recognize_once"方案：本地 VAD 切句后整段发、发完 FINISH 拿结果。可行但每句新建连接，
     且「说完一句才翻」的本质没变（用户嫌"跟没接 API 一样"）。
  2. "MID_TEXT 增量翻译"方案：本想用中间结果边说边翻，但实测发现**百度的 MID_TEXT 是全文累积**
     （连续说话时从开头累积到当前），不是一句一句，增量翻译去抖器无法触发。
- **最终方案（当前架构，实测有效）**：**长连接 + MID 实时英文 + 本地 VAD 主动断句(cut) + FIN 精翻**。
  - 长连接喂音频，`on_mid` 实时更新英文（`set_en`），并对**稳定**的中间结果做增量翻译粗翻。
  - **关键创新**：`StreamASR.cut()` 主动断句——本地 VAD 检测到说话停顿（280ms）就发 FINISH，
    强制百度**立即**吐出这句的 FIN_TEXT，不等它自己慢吞吞断句。
  - `_on_close` 里自动 `_spawn()` 重建连接继续识别下一句（断句-重连循环）。
  - `on_final` 拿到定稿结果精翻覆盖粗翻。
  - **实测（test_cut.py）**：主动 cut 后 FIN_TEXT 仅 0.2-0.4s 就返回（对比不 cut 要等音频全放完）。
- **鉴权**：ASR 用 AK/SK 换 access_token，token 放 URL 参数 `?access_token=xxx`（不是 Bearer header，
  否则报 217 IAM auth error）。ASR 的 AK/SK 与翻译的 appid/secret 是**两套独立体系**，都在 config.json。

**当前 config.json 里已填好**：`baidu`（翻译 appid/secret/plan=advanced）、
`asr_online`（ASR api_key/secret_key）。`asr_online.api_key` 非空即走云端流式识别。

## 四、技术栈与关键文件

| 文件 | 作用 | 备注 |
|---|---|---|
| `main.py` | 主流程/配置/命令行 | push→set_zh 两级上屏在这里 |
| `capture.py` | 环回采集，自动跟随出声设备 | 已实现，稳定 |
| `vad.py` | 能量法语音分段（自适应底噪） | 手机端 1.94 门控思路（1.6x）可参考 |
| `asr.py` | faster-whisper + 幻觉过滤 | no_speech_prob/avg_logprob/compression_ratio |
| `mt.py` | opus-mt 英译中 | beam=2；docstring 还写着 4，过时 |
| `overlay.py` | Win32 置顶字幕窗/托盘/热键 | 本机无 tkinter，故意用 GDI |
| `doctor.py` / `doctor.bat` | 声卡体检 | 排障首选 |

## 五、改进方向（建议，按优先级）

1. **接入百度在线翻译**（和手机端对齐，质量/速度显著提升）—— **已实现（2026-11-29）**：
   - 新增 `online_mt.py`：`OnlineTranslator`，对齐手机端 OnlineTranslator.java 逻辑
     （MD5 签名 / 本地限速 / 连续失败 3 次熔断 30s / keep-alive / 失败返回 None）
   - `mt.py` 的 `Translator` 增加 `online=` 参数：在线优先，限速/熔断/失败自动回退本地 Marian
   - `main.py` 的 `boot()` 用 `build_online_translator(cfg)` 构建在线翻译器传入
   - 配置在 `config.json` 的 `baidu` 段：`appid` / `secret` / `plan`（standard=1QPS / advanced=10QPS）
   - ⚠️ key 已泄露过一次——**不要硬编码 key，从 config.json 读**；当前 config.json 密钥为空，
     填上 `appid`+`secret` 后重启即生效，未填则纯本地 Marian 兜底
   - **待办**：用户提供 appid+secret 后填入 config.json，实测在线翻译质量/速度
2. CPU 充裕时把 `cpu_threads` 提到 10–12（20 核机器），识别约 7 倍速可再压延迟
   —— **已做并实测**：config.json 写 `cpu_threads: 12`；实测 8/12/16/20 线程识别耗时
   1.58/1.52/1.57/1.66s，**12 为甜点**，16、20 反因调度开销变慢，勿再调高。
   `mt_threads: 4` 保持不动（本地 Marian 仅兜底用）。
3. 出字幕延迟：说话停顿 0.62s 判定断句 + 识别 ≈ 1.5–2s，可试 VAD 调激进一点
   —— **已做**：`vad.py` silence_ms 620→420、max_utt_s 14→8、min_speech_ms 420→380、
   门控阈值 2.6→1.9 倍底噪（参考手机端 1.6 倍思路）。断句等待从 0.62s 压到 0.42s。
   ⚠️ 门控更敏感后，纯 BGM 视频可能更容易偶发误触发，若误字幕增多可把阈值调回 2.2 左右。

## 六、不要踩的坑

- `.venv` 是装的依赖所在，别用全局 `pip install`（之前装错环境出过问题），统一 `.\.venv\Scripts\python.exe -m pip install`
- `models/` 里的模型目录名被代码引用，改名要同步改 `config.json` / 代码
- bat 文件保持纯 ASCII（中文提示用英文写或转义）
- 本机 Python 无 tkinter，任何 GUI 方案都要绕开它
