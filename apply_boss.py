#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BOSS 直聘全自动投递（详情页点「立即沟通」→ 聊天页发定制招呼语 + 定制简历图）

用法：
  python _apply_boss.py "assets/2026-11-22_16-32-39"              # 演练，不发送
  python _apply_boss.py "assets/2026-11-22_16-32-39" --yes        # 真投
  python _apply_boss.py <run> --yes --only 1,3 --interval 90      # 只投指定序号
  python _apply_boss.py <run> --yes --limit 5 --no-image          # 限量、不发图

设计要点（都在 4.1.1.4 上实测过）：
  * 详情页按钮 .btn-startchat 文本为「立即沟通」= 未沟通；「继续沟通」= 已建会话
  * 点完会直接跳到 https://www.zhipin.com/web/geek/chat ，详情页没有输入框
  * 聊天输入框 = textarea.input，发送 = input(Keys.ENTER)
  * ta.value 恒为空、ta.click()/rect 抛 NoRectError —— 都不能用于判断
  * 简历图入口 = 聊天页第 0 个 input[type=file]（accept 含 image/*），input() 即发出
  * 是否发出用 .message-item 数量变化判断
"""
import argparse
import glob
import json
import os
import sys
import time

from DrissionPage import WebPage, ChromiumOptions
from DrissionPage.common import Keys

CHAT_URL = "https://www.zhipin.com/web/geek/chat"
LIMIT_HINTS = ("今日沟通上限", "沟通上限", "操作过于频繁", "发送频率", "已达上限", "明天再来")
CITY_PREFIX = ("成都市", "重庆市", "北京市", "上海市", "广州市", "深圳市", "成都", "重庆")


def log(msg):
    print(msg, flush=True)


# ---------------------------------------------------------------- 限速记录
SEND_LOG = "apply_send_log.jsonl"        # 每次真发成功追加一行，用于按小时限速
HISTORY_LOG = "apply_results_history.jsonl"  # 每次运行的结果追加存档（结果文件本身会被覆盖）


def hour_count(run_dir, window=3600):
    """近 window 秒内真发成功的条数。"""
    p = os.path.join(run_dir, "state", SEND_LOG)
    if not os.path.isfile(p):
        return 0
    now = time.time()
    n = 0
    with open(p, encoding="utf-8") as f:
        for line in f:
            try:
                ts = float(json.loads(line)["ts"])
            except Exception:
                continue
            if now - ts < window:
                n += 1
    return n


def mark_sent(run_dir, res, note=""):
    p = os.path.join(run_dir, "state", SEND_LOG)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.time(), "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                            "index": res.get("index"), "company": res.get("company"),
                            "position": res.get("position"), "note": note},
                           ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- 数据准备
def load_jobs(run_dir):
    p = os.path.join(run_dir, "state", "qualified_jobs.json")
    with open(p, encoding="utf-8") as f:
        jobs = json.load(f)
    out = []
    for i, j in enumerate(jobs, 1):
        out.append({
            "index": i,
            "link": j.get("link", ""),
            "company": j.get("公司", ""),
            "position": j.get("职位", ""),
            "salary": j.get("薪资", ""),
            "city": j.get("城市", ""),
        })
    return out


def company_keys(name):
    """把公司名拆成可比的短词（去掉城市前缀后取前 2-4 字，外加滑窗）。"""
    stripped = name
    for pre in CITY_PREFIX:
        if stripped.startswith(pre):
            stripped = stripped[len(pre):]
            break
    keys = []
    for n in (2, 3, 4):
        if len(stripped) >= n:
            keys.append(stripped[:n])
    # 滑窗兜底（应对会话列表里显示的是全名或截断名）
    for i in range(0, max(1, len(stripped) - 1)):
        keys.append(stripped[i:i + 2])
    seen, uniq = set(), []
    for k in keys:
        if k not in seen:
            seen.add(k)
            uniq.append(k)
    return uniq


def find_job_dir(run_dir, index, company):
    """在 deliver/ 下找该序号 + 公司匹配的目录（deliver 里有旧编号残留，必须按公司过滤）。"""
    base = os.path.join(run_dir, "deliver")
    keys = company_keys(company)
    cands = []
    for d in glob.glob(os.path.join(base, "#%d-*" % index)):
        name = os.path.basename(d)
        score = sum(1 for k in keys if k in name)
        if score:
            cands.append((score, d))
    if not cands:
        return None
    cands.sort(key=lambda x: (-x[0], -len(os.path.basename(x[1]))))
    return cands[0][1]


def load_greeting(run_dir, index, company):
    p = os.path.join(run_dir, "materials")
    for f in glob.glob(os.path.join(p, "greeting_%d_*.txt" % index)):
        txt = open(f, encoding="utf-8").read().strip()
        if txt:
            return txt, os.path.basename(f)
    d = find_job_dir(run_dir, index, company)
    if d:
        for md in glob.glob(os.path.join(d, "*.md")):
            text = open(md, encoding="utf-8").read()
            pos = text.find("## 招呼语")
            if pos < 0:
                continue
            body, buf = text[pos:].split("\n"), []
            for line in body[1:]:
                if line.startswith("## ") or line.startswith("# "):
                    break
                if line.strip():
                    buf.append(line.strip())
            if buf:
                return " ".join(buf)[:290], "md:" + os.path.basename(md)
    return None, None


def load_png(run_dir, index, company):
    d = find_job_dir(run_dir, index, company)
    if not d:
        return None
    pngs = [p for p in glob.glob(os.path.join(d, "*.png")) if os.path.getsize(p) > 50 * 1024]
    return pngs[0] if pngs else None


# ---------------------------------------------------------------- 浏览器
def build_page(base):
    # 优先 attach 已经在跑的调试实例（open_boss.cmd 起的那个），这样登录态和爬虫共用一份，
    # 不会因为新起实例抢同一个 user-data-dir 而读不到 cookie。
    try:
        import urllib.request
        urllib.request.urlopen("http://127.0.0.1:9222/json/version", timeout=2).read()
        from DrissionPage import ChromiumPage
        _p = ChromiumPage(addr_or_opts="127.0.0.1:9222")
        _p._boss_attached = True
        return _p
    except Exception:
        pass
    co = ChromiumOptions()
    co.set_argument("--user-data-dir=%s" % os.path.join(base, "assets", "chrome_user_data"))
    co.set_argument("--disable-blink-features=AutomationControlled")
    co.set_argument("--start-maximized")
    return WebPage(chromium_options=co)


def page_text(dp):
    try:
        return dp.ele("css:body", timeout=1).text or ""
    except Exception:
        return ""


def hit_limit(dp):
    """只看 toast / 弹窗，不看整个 body —— 详情页的登录浮层里也有「验证码」「登录」等字样。"""
    for sel in ("css:.toast", "css:.boss-toast", "css:.dialog-wrap", "css:.chat-restrict"):
        el = dp.ele(sel, timeout=0.5)
        if not el:
            continue
        text = el.text or ""
        if any(h in text for h in LIMIT_HINTS):
            return True
    return False


def logged_in(dp, timeout=35):
    """页面里出现会话列表 / 头像才算登录；只看「登录」二字会误判（页脚也有）。"""
    if "login" in (dp.url or ""):
        return False
    deadline = time.time() + timeout
    while time.time() < deadline:
        if dp.eles("css:.friend-content-warp"):
            return True
        if dp.ele("css:.nav-figure", timeout=1) or dp.ele("css:#header .user-nav", timeout=1):
            return True
        me = os.environ.get("BOSS_USER_NAME", "").strip()
        if me and me in (page_text(dp) or ""):
            return True
        time.sleep(2)
    return "扫码登录" not in page_text(dp) and "登录/注册" not in page_text(dp)


def find_conv_index(dp, company, tries=3):
    keys = company_keys(company)
    for _ in range(tries):
        items = dp.eles("css:.friend-content-warp")
        if items:
            best, best_score = None, 0
            for idx, it in enumerate(items):
                text = (it.text or "").replace("\n", " ")
                score = sum(1 for k in keys if k in text)
                if score > best_score:
                    best, best_score = idx, score
            if best is not None and best_score >= 2:
                return best
        time.sleep(2)
    return None


def goto_chat(dp):
    if "/web/geek/chat" not in dp.url:
        dp.get(CHAT_URL)
        time.sleep(6)
    else:
        time.sleep(3)


def send_text(dp, text, before=None):
    """发文字；返回是否成功（用 message-item 数量变化判断）。"""
    ta = dp.ele("css:textarea.input", timeout=6)
    if ta is None:
        return False, "找不到聊天输入框"
    if before is None:
        before = len(dp.eles("css:.message-item"))
    ta.input(text)
    time.sleep(0.6)
    ta.input(Keys.ENTER)
    time.sleep(3.5)
    after = len(dp.eles("css:.message-item"))
    return after > before, "消息 %d->%d" % (before, after)


def upload_image(dp, png):
    inputs = dp.eles("css:input[type=file]")
    if not inputs:
        return False, "找不到文件输入框"
    target = None
    for el in inputs:
        if "image" in (el.attr("accept") or ""):
            target = el
            break
    if target is None:
        return False, "没有图片类型的 input"
    before = len([i for i in dp.eles("css:.chat-conversation img")
                  if "/chat/file/" in (i.attr("src") or "")])
    target.input(os.path.abspath(png))
    time.sleep(6)
    after = len([i for i in dp.eles("css:.chat-conversation img")
                 if "/chat/file/" in (i.attr("src") or "")])
    return after > before, "图片 %d->%d" % (before, after)


# ---------------------------------------------------------------- 单个岗位
def apply_one(dp, job, args):
    res = {"index": job["index"], "company": job["company"], "position": job["position"],
           "status": "unknown", "detail": []}

    if not job["link"]:
        res.update(status="skip", detail=["没有岗位链接"])
        return res

    dp.get(job["link"])
    time.sleep(4)
    if hit_limit(dp):
        res.update(status="limit", detail=["页面提示达到沟通上限/验证码"])
        return res

    btn = None
    for sel in ("css:.btn-startchat", "css:a.btn-startchat", "css:.op-btn-chat"):
        btn = dp.ele(sel, timeout=3)
        if btn:
            break
    if btn is None:
        res.update(status="no_button", detail=["没找到「立即沟通」按钮（可能已下线）"])
        return res

    label = (btn.text or "").strip()
    already = "继续沟通" in label
    res["button"] = label

    if already and args.skip_contacted:
        res.update(status="skip", detail=["已是「继续沟通」，按 --skip-contacted 跳过"])
        return res

    if not already:
        btn.click()
        time.sleep(5)
        # 点完按钮不一定跳转（有时只发邀请、有时弹 toast），以按钮文本变化为准
        try:
            now = (dp.ele("css:.btn-startchat", timeout=3).text or "").strip()
        except Exception:
            now = ""
        if not now or "继续沟通" not in now:
            # 再点一次浏览器里可能出现的「登录」浮层之外的部分没有意义，直接去看会话列表
            pass
        res["detail"].append("已点「立即沟通」" + ("（按钮已变「继续沟通」）" if "继续沟通" in now else ""))
    else:
        res["detail"].append("已是「继续沟通」，直接进会话")

    goto_chat(dp)
    if hit_limit(dp):
        res.update(status="limit", detail=res["detail"] + ["聊天页提示达到上限"])
        return res

    idx = find_conv_index(dp, job["company"])
    if idx is None:                        # 新会话可能还没出现在列表里，刷新一次再看
        dp.get(CHAT_URL)
        time.sleep(7)
        idx = find_conv_index(dp, job["company"], tries=4)
    if idx is None:
        res.update(status="no_chat", detail=res["detail"] + ["会话列表里找不到该公司"])
        return res
    dp.eles("css:.friend-content-warp")[idx].click()
    time.sleep(3)

    greeting = load_greeting(args.run_dir, job["index"], job["company"])
    text, src = greeting
    before = len(dp.eles("css:.message-item"))
    if text:
        ok, msg = send_text(dp, text, before)
        res["detail"].append("招呼语 %s（%s）" % (msg, src))
        if not ok:
            res["detail"].append("招呼语发送失败")
    else:
        res["detail"].append("没有招呼语文件，跳过发文字")

    if not args.no_image:
        png = load_png(args.run_dir, job["index"], job["company"])
        if png:
            ok, msg = upload_image(dp, png)
            res["detail"].append("简历图 %s（%s）" % (msg, os.path.basename(png)))
        else:
            res["detail"].append("没有找到简历 PNG")

    res["status"] = "sent"
    return res


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser(description="BOSS 全自动投递")
    ap.add_argument("run_dir", help="运行目录，如 assets/2026-11-22_16-32-39")
    ap.add_argument("--yes", action="store_true", help="真的发送（不加只演练）")
    ap.add_argument("--only", default="", help="只处理这些序号，逗号分隔，如 1,3,5")
    ap.add_argument("--limit", type=int, default=0, help="本次最多处理几个")
    ap.add_argument("--interval", type=int, default=110, help="两个岗位之间的间隔秒数")
    ap.add_argument("--max-per-hour", type=int, default=30,
                    help="滚动 60 分钟内最多真发几条（0 表示不限）")
    ap.add_argument("--no-image", action="store_true", help="不发送简历图")
    ap.add_argument("--skip-contacted", action="store_true",
                    help="已显示「继续沟通」的岗位直接跳过（默认会进去补发招呼语）")
    args = ap.parse_args()

    base = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                       "boss-crawler-skill"))
    run_dir = args.run_dir if os.path.isabs(args.run_dir) else os.path.join(base, args.run_dir)
    args.run_dir = run_dir
    if not os.path.isdir(run_dir):
        sys.exit("运行目录不存在：%s" % run_dir)

    jobs = load_jobs(run_dir)
    if args.only:
        wanted = {int(x) for x in args.only.split(",") if x.strip()}
        jobs = [j for j in jobs if j["index"] in wanted]
    if args.limit:
        jobs = jobs[: args.limit]

    log("运行目录：%s" % run_dir)
    log("待处理 %d 个岗位%s" % (len(jobs), "" if args.yes else "（演练模式，不会真的发送）"))
    for j in jobs:
        g, src = load_greeting(run_dir, j["index"], j["company"])
        png = load_png(run_dir, j["index"], j["company"])
        log("  #%d %s / %s  招呼语=%s  图=%s" % (
            j["index"], j["company"], j["position"],
            ("%d 字" % len(g)) if g else "缺失",
            os.path.basename(png) if png else "缺失"))

    if not args.yes:
        log("\n演练结束。确认无误后加 --yes 真投。")
        return

    dp = build_page(base)
    results = []
    try:
        dp.get(CHAT_URL)
        time.sleep(7)
        if not logged_in(dp):
            dp.get(CHAT_URL)                 # 页面可能只加载了一半，刷新一次再判
            time.sleep(6)
        if not logged_in(dp):
            log("!! 未登录，请先在弹出的浏览器里扫码登录后重跑")
            return
        stop = False
        for n, job in enumerate(jobs, 1):
            if args.max_per_hour:
                done = hour_count(run_dir)
                if done >= args.max_per_hour:
                    log("\n!! 近 1 小时已发 %d 条，达到上限 %d，本次收工（剩下的等下一小时）"
                        % (done, args.max_per_hour))
                    stop = True
                    break
            log("\n[%d/%d] #%d %s" % (n, len(jobs), job["index"], job["company"]))
            try:
                res = apply_one(dp, job, args)
            except Exception as exc:                     # 单个岗位失败不影响后续
                res = {"index": job["index"], "company": job["company"],
                       "position": job["position"], "status": "error",
                       "detail": ["%s: %s" % (type(exc).__name__, exc)]}
            results.append(res)
            if res["status"] == "sent":
                mark_sent(run_dir, res)
                log("    本小时已发 %d 条%s" % (
                    hour_count(run_dir),
                    "（上限 %d）" % args.max_per_hour if args.max_per_hour else ""))
            log("    -> %s ｜ %s" % (res["status"], " / ".join(res.get("detail", []))))
            if res["status"] == "limit":
                log("!! 触发上限，停止本次投递")
                stop = True
            if stop:
                break
            if n < len(jobs):
                time.sleep(args.interval)
    finally:
        out = os.path.join(run_dir, "state", "auto_apply_results.json")
        try:
            json.dump({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "results": results},
                      open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
            log("\n结果已写入 %s" % out)
        except Exception as exc:
            log("写结果文件失败：%s" % exc)
        try:                                   # 追加存档，避免这一批结果被下次覆盖后丢失
            hist = os.path.join(run_dir, "state", HISTORY_LOG)
            with open(hist, "a", encoding="utf-8") as f:
                f.write(json.dumps({"time": time.strftime("%Y-%m-%d %H:%M:%S"),
                                    "only": args.only, "results": results},
                                   ensure_ascii=False) + "\n")
        except Exception:
            pass
        if getattr(dp, "_boss_attached", False):
            # attach 模式：绝不关标签页——只有一个标签时关掉会让 Chrome 整体退出，
            # 浏览器进程一没，cookie 来不及落盘，下次就掉登录。挪到空白页即可。
            try:
                if len(dp.tabs) <= 1:
                    dp.new_tab("about:blank")
                dp.get("about:blank")
            except Exception:
                pass
        else:
            dp.quit()

    ok = [r for r in results if r["status"] == "sent"]
    log("\n成功 %d ｜ 跳过/失败 %d" % (len(ok), len(results) - len(ok)))
    for r in results:
        log("  #%d %s -> %s" % (r["index"], r["company"], r["status"]))


if __name__ == "__main__":
    main()
