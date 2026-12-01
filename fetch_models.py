# -*- coding: utf-8 -*-
"""并发分段下载模型（ModelScope 镜像，纯标准库，支持断点续传 + 自动重试）。

国内镜像单连接常被限速到 ~90KB/s，多段并发通常能到 2-4MB/s；
连接会被掐，所以每段都带重试，已下字节不浪费。
"""

import os
import sys
import threading
import time
import urllib.request

MS = 'https://modelscope.cn/models/%s/resolve/master/%s'
UA = {'User-Agent': 'Mozilla/5.0'}
PARTS = 6


def _size(url):
    req = urllib.request.Request(url, headers=dict(UA, Range='bytes=0-0'))
    with urllib.request.urlopen(req, timeout=30) as resp:
        cr = resp.headers.get('Content-Range') or ''
        if '/' in cr:
            tail = cr.rsplit('/', 1)[-1].strip()
            if tail.isdigit():
                return int(tail)
        return int(resp.headers.get('Content-Length') or 0)


def _part(url, start, end, path, counter, idx, stop):
    """下载 [start, end]，已存在的部分自动续传。"""
    have = os.path.getsize(path) if os.path.exists(path) else 0
    pos = start + min(have, end - start + 1)
    counter[idx] = pos - start
    fails = 0
    while pos <= end and not stop.is_set():
        try:
            req = urllib.request.Request(
                url, headers=dict(UA, Range='bytes=%d-%d' % (pos, end)))
            with urllib.request.urlopen(req, timeout=25) as resp:
                mode = 'r+b' if os.path.exists(path) else 'wb'
                with open(path, mode) as fh:
                    fh.seek(pos - start)
                    while pos <= end and not stop.is_set():
                        chunk = resp.read(131072)
                        if not chunk:
                            break
                        fh.write(chunk)
                        pos += len(chunk)
                        counter[idx] = pos - start
                        fails = 0
        except Exception:  # noqa: BLE001
            fails += 1
            if fails > 60:
                return
            time.sleep(min(1.5 * fails, 8))
    return


def fetch(url, dest, parts=PARTS):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    total = _size(url)
    if not total:
        raise RuntimeError('取不到大小: %s' % url)
    if os.path.exists(dest) and os.path.getsize(dest) == total:
        print('  跳过(已完整) %s' % os.path.basename(dest), flush=True)
        return True

    seg = total // parts + 1
    counter = [0] * parts
    stop = threading.Event()
    tmp = ['%s.p%d' % (dest, i) for i in range(parts)]
    threads = []
    ranges = []
    for i in range(parts):
        s = i * seg
        e = min(total - 1, s + seg - 1)
        if s > e:
            break
        ranges.append((s, e))
        th = threading.Thread(target=_part, args=(url, s, e, tmp[i], counter, i, stop), daemon=True)
        th.start()
        threads.append(th)

    t0 = time.time()
    while any(th.is_alive() for th in threads):
        done = sum(counter)
        speed = done / max(0.1, time.time() - t0) / 1048576
        sys.stdout.write('\r  %-22s %5.1f%%  %.2f MB/s  %d/%d MB   '
                         % (os.path.basename(dest), done * 100.0 / total, speed,
                            done // 1048576, total // 1048576))
        sys.stdout.flush()
        time.sleep(1.0)
    print('', flush=True)

    # 校验每段长度，短了说明没下完
    got_all = True
    for (s, e), p in zip(ranges, tmp):
        want = e - s + 1
        have = os.path.getsize(p) if os.path.exists(p) else 0
        if have != want:
            got_all = False
            print('  段 %s 缺 %d 字节（%d/%d）' % (os.path.basename(p), want - have, have, want), flush=True)
    if not got_all:
        return False

    with open(dest, 'wb') as out:
        for p in tmp:
            with open(p, 'rb') as fh:
                while True:
                    block = fh.read(1048576)
                    if not block:
                        break
                    out.write(block)
            os.remove(p)
    got = os.path.getsize(dest)
    print('  %s 完成 %.1f MB / 期望 %.1f MB，用时 %.0fs'
          % (os.path.basename(dest), got / 1048576, total / 1048576, time.time() - t0), flush=True)
    if got != total:
        os.remove(dest)
        return False
    return True


JOBS = [
    ('Systran/faster-whisper-small', [
        ('config.json', 'models/faster-whisper-small/config.json'),
        ('tokenizer.json', 'models/faster-whisper-small/tokenizer.json'),
        ('vocabulary.txt', 'models/faster-whisper-small/vocabulary.txt'),
        ('model.bin', 'models/faster-whisper-small/model.bin'),
    ]),
    ('Helsinki-NLP/opus-mt-en-zh', [
        ('config.json', 'models/opus-mt-en-zh/config.json'),
        ('generation_config.json', 'models/opus-mt-en-zh/generation_config.json'),
        ('tokenizer_config.json', 'models/opus-mt-en-zh/tokenizer_config.json'),
        ('vocab.json', 'models/opus-mt-en-zh/vocab.json'),
        ('source.spm', 'models/opus-mt-en-zh/source.spm'),
        ('target.spm', 'models/opus-mt-en-zh/target.spm'),
        ('pytorch_model.bin', 'models/opus-mt-en-zh/pytorch_model.bin'),
    ]),
]


def main():
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    ok = True
    for repo, files in JOBS:
        print('== %s ==' % repo, flush=True)
        for name, dest in files:
            url = MS % (repo, name)
            try:
                if not fetch(url, dest):
                    ok = False
                    print('  !! 未完成: %s' % dest, flush=True)
            except Exception as exc:  # noqa: BLE001
                ok = False
                print('  !! 失败 %s: %s' % (name, exc), flush=True)
    print('ALL DONE' if ok else 'FINISHED WITH ERRORS', flush=True)


if __name__ == '__main__':
    main()
