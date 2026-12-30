#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
手动刷新内置 NOAA CPC ONI 快照（供 app 离线兜底使用）。

做三件事：
  1. 联网抓取 NOAA CPC ONI v5（oni.ascii.txt）；
  2. 校验格式、季月连续性、与本地快照的新旧关系（不允许倒退）；
  3. 仅当出现新季月（或同季月数值被修订）时，覆盖 build/app/assets/enso_oni.txt。

默认只改这一个快照文件：不构建 APK、不升版本、不发版、不同步仓库。
（app 运行时本身每周也会联网刷新 ONI，本脚本只负责把内置兜底快照保持最新。）

用法：
  python3 build/refresh_enso.py            # 检查并在有新数据时更新快照
  python3 build/refresh_enso.py --dry-run  # 只检查对比，不写文件
  python3 build/refresh_enso.py --file /path/to/enso_oni.txt   # 指定目标文件
"""
import argparse
import gzip
import os
import sys
import time
import urllib.request
from datetime import datetime

URL = "https://www.cpc.ncep.noaa.gov/data/indices/oni.ascii.txt"
SEASONS = ["DJF", "JFM", "FMA", "MAM", "AMJ", "MJJ",
           "JJA", "JAS", "ASO", "SON", "OND", "NDJ"]
MIN_ROWS = 400          # 1950 年以来应有 900+ 个季月，低于此值视为残缺数据
MAX_ABS_ANOM = 5.0      # ONI 合理范围保护（℃）


def fetch_text(url, retries=3, timeout=20):
    last_err = None
    for k in range(retries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "dajun-calculator-enso-refresh/1.0",
                "Accept-Encoding": "gzip",
            })
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                return raw.decode("utf-8", errors="replace")
        except Exception as e:  # noqa: BLE001
            last_err = e
            time.sleep(1.5 * (k + 1))
    raise RuntimeError("抓取失败: %s" % last_err)


def parse(text):
    """解析 ONI 文本，返回 (records, header_lines)。

    record = (season, year, total, anom, ordinal)
    ordinal 用于比较季月先后：year*12 + 季序号。
    """
    recs, meta = [], []
    if not text:
        return recs, meta
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        t = line.strip()
        if not t:
            continue
        p = t.split()
        if p[0].upper() == "SEAS" or len(p) != 4:
            meta.append(line.rstrip())
            continue
        season, year_s, total_s, anom_s = p[0].upper(), p[1], p[2], p[3]
        if season not in SEASONS:
            meta.append(line.rstrip())
            continue
        try:
            year = int(year_s)
            total = float(total_s)
            anom = float(anom_s)
        except ValueError:
            raise ValueError("无法解析行: %s" % line.strip())
        recs.append((season, year, total, anom, year * 12 + SEASONS.index(season)))
    return recs, meta


def validate(recs, label):
    if len(recs) < MIN_ROWS:
        raise ValueError("%s 记录数过少（%d < %d），疑似残缺或来源异常" % (label, len(recs), MIN_ROWS))
    prev = None
    for i, r in enumerate(recs):
        season, year, total, anom, ordv = r
        if not (1900 <= year <= 2100):
            raise ValueError("%s 年份异常: %s %s" % (label, season, year))
        if abs(anom) > MAX_ABS_ANOM:
            raise ValueError("%s ONI 距平异常: %s %s %.2f" % (label, season, year, anom))
        if prev is not None and ordv != prev + 1:
            raise ValueError("%s 季月不连续或乱序: 第 %d 条 %s %s（前一条序 %d）"
                             % (label, i + 1, season, year, prev))
        prev = ordv
    return True


def fmt_rec(r):
    season, year, total, anom, _ = r
    return "%s %d  ONI %+.2f℃" % (season, year, anom)


def fmt_span(recs):
    if not recs:
        return "-"
    a, b = recs[0], recs[-1]
    return "%s %d – %s %d（%d 个季月）" % (a[0], a[1], b[0], b[1], len(recs))


def normalize(text):
    """统一换行与行尾空白，保证与 NOAA 原格式一致且以换行结尾。"""
    lines = [ln.rstrip() for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser(description="手动刷新内置 NOAA CPC ONI 快照（不构建、不发版）")
    ap.add_argument("--dry-run", action="store_true", help="只检查对比，不写任何文件")
    ap.add_argument("--file", help="目标快照路径（默认 build/app/assets/enso_oni.txt）")
    ap.add_argument("--url", default=URL, help="数据源地址（默认 NOAA CPC ONI）")
    args = ap.parse_args()

    script_dir = os.path.dirname(os.path.abspath(__file__))
    default_target = os.path.join(script_dir, "app", "assets", "enso_oni.txt")
    target = os.path.abspath(args.file) if args.file else default_target

    print("来源：%s" % args.url)
    print("目标：%s" % target)

    # 1) 本地快照
    local_text = ""
    local_recs = []
    if os.path.exists(target):
        with open(target, "r", encoding="utf-8", errors="replace") as f:
            local_text = f.read()
        try:
            local_recs, _ = parse(local_text)
        except ValueError as e:
            print("本地快照解析失败，将按新建处理：%s" % e)
            local_recs = []
    if local_recs:
        print("本地：%s" % fmt_rec(local_recs[-1]))
        print("      %s" % fmt_span(local_recs))
    else:
        print("本地：无有效快照")

    # 2) 在线数据
    try:
        remote_text = fetch_text(args.url)
        remote_recs, meta = parse(remote_text)
        validate(remote_recs, "在线数据")
    except Exception as e:  # noqa: BLE001
        print("失败：%s" % e, file=sys.stderr)
        return 1
    print("在线：%s" % fmt_rec(remote_recs[-1]))
    print("      %s" % fmt_span(remote_recs))

    # 3) 对比
    if local_recs:
        l_last, r_last = local_recs[-1], remote_recs[-1]
        if r_last[4] < l_last[4]:
            print("\n结论：在线最新季月（%s）早于本地（%s），疑似镜像延迟，未改动。"
                  % (fmt_rec(r_last), fmt_rec(l_last)), file=sys.stderr)
            return 2
        if r_last[4] == l_last[4]:
            # 同季月：检查共有季月数值是否被修订
            lmap = {(r[0], r[1]): r[3] for r in local_recs}
            revised = [r for r in remote_recs if (r[0], r[1]) in lmap and abs(r[3] - lmap[(r[0], r[1])]) > 0.001]
            if not revised:
                print("\n结论：已是最新，未改动。")
                return 0
            print("\n发现 %d 个季月 ONI 值被修订（最近：%s），准备更新。" % (len(revised), fmt_rec(revised[-1])))
        else:
            new = [r for r in remote_recs if r[4] > l_last[4]]
            print("\n发现新数据 %d 个季月：" % len(new))
            for r in new:
                print("  + %s" % fmt_rec(r))

    # 4) 写盘（原子替换 + 备份旧文件）
    if args.dry_run:
        print("（--dry-run：仅检查，未写入）")
        return 0

    out = normalize(remote_text)
    if not out.strip():
        print("失败：在线返回内容为空，未改动。", file=sys.stderr)
        return 1
    if out == local_text:
        print("\n结论：内容与本地完全一致，未改动。")
        return 0

    os.makedirs(os.path.dirname(target), exist_ok=True)
    if os.path.exists(target):
        backup_dir = os.path.join(script_dir, "backup") if target == default_target else os.path.dirname(target)
        os.makedirs(backup_dir, exist_ok=True)
        backup = os.path.join(backup_dir, "enso_oni.txt.bak")
        with open(target, "rb") as src, open(backup, "wb") as dst:
            dst.write(src.read())
        print("\n已备份旧快照到：%s" % backup)

    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(out)
    os.replace(tmp, target)
    print("已更新：%s（%s）" % (target, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    print("提示：仅内置快照已更新；未构建 APK、未升版本、未同步仓库。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
