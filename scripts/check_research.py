"""Optional offline smoke test. Requires local Chrome and Playwright for Python."""

import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright, expect

target = (Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "web/dist/XAUUSDm.html")
pw = sync_playwright().start()
browser = pw.chromium.launch(channel="chrome", headless=True, args=["--disable-background-networking"])

try:
    p = browser.new_page(viewport={"width":1440,"height":900}, timezone_id="Asia/Shanghai", offline=True)
    errors, requests = [], []
    p.on("pageerror", lambda error: errors.append(str(error)))
    p.on("request", lambda r:requests.append(r.url) if not r.url.startswith("file:") else None)
    p.set_default_timeout(4000)
    expect.set_options(timeout=3000)
    p.goto(target.resolve().as_uri())

    def button(name):
        return p.get_by_role("button",name=name,exact=True).first

    def click(name):
        button(name).click()

    def frame(name):
        p.locator(".frames").get_by_text(name,exact=True).click()

    def date(value):
        click("定位回放时间")
        p.locator("input[type=datetime-local]").first.fill(value.replace(" ","T"))
        click("定位到此时刻")
        expect(clock).to_have_text(value)

    def upload(raw):
        with p.expect_file_chooser() as picked:
            click("打开快照")
        picked.value.set_files({"name":"snapshot.json","mimeType":"application/json","buffer":raw})
    clock=p.get_by_test_id("time")
    expect(clock).to_be_visible()
    original = p.locator("#sample").text_content()
    data = json.loads(json.loads(original)["payload"])
    # A failed import must preserve the previous review position.
    date("2026-12-01 10:07")
    frame("M5")
    upload(original[:-8].encode())
    expect(p.get_by_role("alert")).to_be_visible()
    expect(clock).to_have_text("2026-12-01 10:07")
    click("关闭提示")
    expect(p.locator(".frames [aria-pressed=true]")).to_have_text("M5")
    print("failed import retained the original view")
    for f,stamp in [("M1","10:06"),("M5","10:00"),("M15","09:45"),("H1","09:00"),("H4","04:00")]:
        frame(f)
        expect(p.locator(".bar-link")).to_contain_text(stamp)
        expect(clock).to_have_text("2026-12-01 10:07")
    frame("M5")
    date("2026-12-01 10:10")
    expect(p.locator(".bar-link")).to_contain_text("10:05")
    click("上一分钟")
    expect(p.locator(".bar-link")).to_contain_text("10:00")
    frame("M1")
    date("2026-11-30 19:17")
    expect(p.locator(".audit")).to_contain_text("0 处")
    click("下一分钟")
    expect(p.locator(".audit")).to_contain_text("1 处 · 1 根")
    date("2026-11-30 19:20")
    expect(p.locator(".audit")).to_contain_text("1 处 · 3 根")
    expect(p.locator(".bar-link")).to_contain_text("19:16")
    click("下一分钟")
    expect(p.locator(".bar-link")).to_contain_text("19:20")
    click("回到起点")
    expect(p.locator(".qp-empty")).to_be_visible()
    expect(p.locator(".audit")).to_contain_text("0 处")
    click("下一分钟")
    expect(p.locator(".audit")).to_contain_text("1 根")
    click("查看完整历史")
    for f,n in zip(["M1","M5","M15","H1","H4"],["5,757","1,151","383","95","23"]):
        frame(f)
        expect(p.locator(".audit")).to_contain_text(n+" 根")
    frame("M1")
    click("定位最新 K 线来源")
    expect(p.locator("dialog")).to_contain_text("2026-12.g0001.parquet")
    expect(p.locator("dialog")).to_contain_text("2879")
    click("关闭")
    print("five periods, timeline, rewind, gap and partition source OK")
    p.locator("select").select_option("10")
    click("从头播放")
    p.wait_for_timeout(480)
    click("暂停")
    settled=clock.inner_text()
    assert settled > "2026-11-29 00:00"
    p.wait_for_timeout(200)
    assert settled==clock.inner_text()
    date("2026-12-01 10:07")
    chart=p.locator(".qp-plot svg")
    box=chart.bounding_box()
    p.mouse.move(box["x"]+box["width"]*.63,box["y"]+80)
    expect(chart.locator(".label")).to_have_count(3)
    p.mouse.wheel(0,-80)
    p.wait_for_timeout(200)
    expect(chart.locator(".label")).to_have_count(1)
    p.mouse.click(box["x"]+box["width"]*.6,box["y"]+90)
    expect(p.locator("dialog")).to_contain_text("数据分区")
    click("关闭")
    click("专注看图")
    click("退出专注")
    print("transport, zoom and source interaction OK")
    # Change all prices strictly after the simulated cutoff. No visible bar,
    # tooltip, volume, summary metric or timestamp may change at that cutoff.

    def encode(payload):
        message=json.dumps(payload,separators=(",",":"))
        return json.dumps({"payload":message,"sha256":hashlib.sha256(message.encode()).hexdigest()}).encode()


    def projection():
        return p.evaluate("""() => [document.querySelector('.quote').innerText,
          document.querySelector('.canvas-row').innerHTML]""")

    click("恢复视图")
    p.mouse.move(0,0)
    date("2026-12-01 10:07")
    p.wait_for_timeout(200)
    before = projection()
    cutoff = 1796119620000  # 2026-12-01T10:07:00Z
    assert datetime.fromisoformat("2026-12-01T10:07:00+00:00").timestamp()*1000 == cutoff
    for tf, minutes in zip(("M1","M5","M15","H1","H4"),(1,5,15,60,240)):
        for row in data["series"][tf]["rows"]:
            if row[0]+minutes*60000>cutoff:
                row[1:5]=[v+300 for v in row[1:5]]
    upload(encode(data))
    expect(clock).not_to_have_text("2026-12-01 10:07")
    date("2026-12-01 10:07")
    p.wait_for_timeout(200)
    assert projection()==before, "look-ahead changed the visible history"
    print("mutating unclosed candles in all five timeframes left the chart and summaries unchanged")

    # Source inspection must retain the exact quote, including fractional cents.
    data["kind"]="snapshot"
    data["series"]["M1"]["rows"][-1][1:5]=[2632.001,2632.005,2632.001,2632.004]
    upload(encode(data))
    expect(p.locator(".badge")).to_have_text("离线快照")
    click("定位最新 K 线来源")
    expect(p.locator("dialog")).to_contain_text("2632.001")
    expect(p.locator("dialog")).to_contain_text("2632.004")
    click("关闭")
    click("数据检查")
    click("重新打开内置样本")
    expect(p.locator(".badge")).to_have_text("合成样本")
    click("定位回放时间")
    p.locator("summary").click()
    for i, val in enumerate(["2026-12-01T00:03","2026-11-30T23:58","2026-12-01T00:05"]):
        p.locator("input[type=datetime-local]").nth(i).fill(val)
    click("定位到此时刻")
    expect(p.locator(".audit")).to_contain_text("5 根")
    click("查看完整历史")
    expect(p.locator(".audit")).to_contain_text("7 根")
    frame("M5")
    expect(p.locator(".audit")).to_contain_text("1 根")
    print("three-decimal OHLC and exact month-crossing interval selection OK")
    for w,h in [(320,680),(390,844),(768,940),(1024,768),(1440,900)]:
        p.set_viewport_size({"width":w,"height":h})
        p.wait_for_timeout(100)
        assert p.evaluate("document.documentElement.scrollWidth")<=w
        assert p.evaluate("""()=>{
          const a=document.querySelector('.quote').getBoundingClientRect();
          const b=document.querySelector('.mode').getBoundingClientRect();
          return a.right<=b.left || b.bottom<=a.top || a.bottom<=b.top;
        }""")
    assert not errors and not requests, (errors,requests)
    print("five viewport widths OK, no uncaught errors or network requests")
finally:
    browser.close()
    pw.stop()
