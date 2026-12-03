"""qamaster2 自检：LM Studio 服务 + 答题格式 + 重复作答。

只使用程序生成的测试图，不截取真实屏幕（避免把桌面内容写进记录）。
运行： "..\\.venv\\Scripts\\python.exe" test_lmstudio.py
"""

import sys
import time

from PIL import Image, ImageDraw, ImageFont

from lmstudio_client import LmStudioClient

try:  # Windows 控制台默认 GBK，强制 UTF-8 防止中文乱码
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

FONT_PATH = r"C:\Windows\Fonts\msyh.ttc"


def _font(size):
    try:
        return ImageFont.truetype(FONT_PATH, size)
    except Exception:
        return ImageFont.load_default()


def img_choice():
    img = Image.new("RGB", (720, 380), "white")
    draw = ImageDraw.Draw(img)
    draw.text((40, 40), "1. Which of the following is a prime number?", fill="black", font=_font(26))
    draw.text((40, 110), "A. 4    B. 6    C. 7    D. 9", fill="black", font=_font(26))
    return img


def img_short():
    img = Image.new("RGB", (760, 420), "white")
    draw = ImageDraw.Draw(img)
    draw.text((40, 40), "2. 简述牛顿第二定律的内容，并写出公式。", fill="black", font=_font(26))
    draw.text((40, 110), "（要求：说明各物理量含义）", fill="black", font=_font(20))
    return img


def img_blank():
    return Image.new("RGB", (600, 300), "white")


def run_case(title, image, expect, extra="", repeat=False, temperature=0.2):
    print(f"\n=== {title} ===")
    started = time.time()
    try:
        answer = LmStudioClient().ask(
            image, extra=extra, repeat=repeat, temperature=temperature
        )
    except Exception as exc:
        print(f"失败：{type(exc).__name__}: {exc}")
        return False, 0.0
    elapsed = time.time() - started
    print(f"回答（{elapsed:.1f}s）：\n{answer}")
    missing = [token for token in expect if token not in answer]
    if missing:
        print(f"断言失败：回答缺少 {missing}")
        return False, elapsed
    print(f"断言通过：包含 {expect}")
    return True, elapsed


def main() -> int:
    client = LmStudioClient()
    print(f"目标模型：{client.model}    服务地址：{client.base_url}")

    ok, message = client.check()
    print(("服务检查通过：" if ok else "服务检查失败：") + message)
    if not ok:
        return 1

    results = [
        run_case("选择题（应输出【题型】+【答案】C）", img_choice(), ["【题型】", "【答案】", "C"]),
        run_case("简答题（应输出简答格式）", img_short(), ["【题型】", "简答题", "【答案】"]),
        run_case("空白图（应拒绝编造）", img_blank(), ["无法判断"]),
        run_case(
            "重复作答（复核提示 + temp 0.7）",
            img_choice(),
            ["【题型】", "【答案】"],
            repeat=True,
            temperature=0.7,
        ),
    ]

    passed = sum(1 for case_ok, _ in results if case_ok)
    times = [t for _, t in results if t]
    print(f"\n结果：{passed}/{len(results)} 项通过", end="")
    if times:
        print(f"，平均耗时 {sum(times) / len(times):.1f}s（最慢 {max(times):.1f}s）")
    else:
        print()
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
