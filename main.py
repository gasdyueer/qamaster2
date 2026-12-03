"""QAMaster2 —— 截图答题助手（本地 LM Studio + qwen3.5-4b）。

紧凑型界面：主窗只有「截图 / 补充 / 回答」三段，坐标、热键、记录等设置
收进独立设置窗，主窗不再需要滚动。

功能：
1. 只作答选择题/简答题，输出统一的【题型】【答案】【解析】格式；
2. 可改快捷键（默认 ` 截图、F2 重答、Esc 取消，可切应用内/全局）；
3. 同一张截图重复作答 1~5 次；
4. 每次截图与回答自动存到 log/，并生成 log/index.html。
"""

import json
import os
import queue
import sys
import threading
import time
import tkinter

import customtkinter as ctk
import pyautogui
import pyperclip
from PIL import Image, ImageDraw, ImageGrab
from pynput import mouse

import settings
from history import History
from hotkeys import HotkeyManager, canonical, is_own_app_foreground
from lmstudio_client import BASE_URL, MODEL_NAME, LmStudioClient, resolve_model
from prompts import build_user_prompt

APP_DIR = settings.APP_DIR

# --- 界面字体（中文优先） ---
FONT_TITLE = ("Microsoft YaHei", 15, "bold")
FONT_BODY = ("Microsoft YaHei", 12)
FONT_SMALL = ("Microsoft YaHei", 11)

GREY = ("gray40", "gray60")
FAINT = ("gray55", "gray50")
NEUTRAL_FG = ("gray85", "gray25")
NEUTRAL_TEXT = ("gray10", "gray90")
NEUTRAL_HOVER = ("gray78", "gray32")

# --- 运行期状态 ---
cfg = settings.load()
client = LmStudioClient(model=cfg.get("model") or MODEL_NAME)
history = History(settings.log_root(cfg), client.requested_model)

click_coordinates = []
capture_event = threading.Event()
cancel_event = threading.Event()
ui_queue = queue.Queue()

model_response_text = ""   # 最后一次成功回答
last_image = None          # 最近一次截图（用于重复作答）
current_record = None      # 当前记录（同一张图的重答共用一个目录）
is_processing = False
is_selecting = False
pending_attempts = 0
attempts_done = 0
text_input_focused = False


# --- 快捷键回调 ---
def on_hotkey(name):
    """pynput 监听线程 -> UI 线程。"""
    ui_queue.put(("hotkey", name))


def should_fire_hotkey(name):
    """决定这次按键要不要真的触发。"""
    if name == "cancel":
        return is_selecting
    if is_processing or is_selecting or text_input_focused:
        return False
    if cfg.get("hotkey_scope") == "app" and not is_own_app_foreground():
        return False
    return True


hotkey_manager = HotkeyManager(on_trigger=on_hotkey, should_fire=should_fire_hotkey)


# --- 鼠标交互与坐标显示 ---
def on_click_select_area(x, y, button, pressed):
    global click_coordinates
    if pressed and button == mouse.Button.left:
        click_coordinates.append((x, y))
        print(f"Selection click at: ({x}, {y})")
        if len(click_coordinates) >= 2:
            capture_event.set()
            return False


def get_screenshot_area_by_selection():
    """全屏等待两次点击；Esc 取消。返回 bbox 或 None。"""
    global click_coordinates, is_selecting
    click_coordinates = []
    capture_event.clear()
    cancel_event.clear()

    app.withdraw()
    time.sleep(0.2)
    status_label.configure(text="点击两个对角点框选区域（Esc 取消）")

    is_selecting = True
    try:
        with mouse.Listener(on_click=on_click_select_area):
            while not capture_event.is_set() and not cancel_event.is_set():
                capture_event.wait(0.1)
    except Exception as exc:
        status_label.configure(text=f"监听鼠标失败：{exc}")
        app.deiconify()
        app.attributes("-topmost", True)
        is_selecting = False
        return None
    finally:
        is_selecting = False

    app.deiconify()
    app.attributes("-topmost", True)

    if cancel_event.is_set():
        status_label.configure(text="已取消框选。")
        return None
    if len(click_coordinates) != 2:
        status_label.configure(text="框选失败，请重试。")
        return None

    x1, y1 = click_coordinates[0]
    x2, y2 = click_coordinates[1]
    bbox = (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
    if bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
        status_label.configure(text="选区无效，请重试。")
        return None
    return bbox


def update_mouse_coordinates_display():
    global show_mouse_coords_active, mouse_coord_update_id
    if show_mouse_coords_active and app.winfo_exists():
        try:
            x, y = pyautogui.position()
            mouse_coords_label.configure(text=f"{x}, {y}")
        except Exception as e:
            mouse_coords_label.configure(text="N/A")
            print(f"Debug: Error getting mouse pos: {e}")
        if show_mouse_coords_active:
            mouse_coord_update_id = app.after(100, update_mouse_coordinates_display)


def toggle_mouse_coords_display():
    global show_mouse_coords_active, mouse_coord_update_id
    show_mouse_coords_active = not show_mouse_coords_active
    if show_mouse_coords_active:
        coords_toggle_button.configure(text="隐藏坐标")
        update_mouse_coordinates_display()
    else:
        coords_toggle_button.configure(text="显示坐标")
        if mouse_coord_update_id:
            app.after_cancel(mouse_coord_update_id)
            mouse_coord_update_id = None
        mouse_coords_label.configure(text="off")


# --- 文本区 ---
def update_textbox_content(textbox, new_content):
    textbox.configure(state="normal")
    textbox.delete("0.0", "end")
    textbox.insert("0.0", new_content)


def append_textbox_content(textbox, extra):
    textbox.configure(state="normal")
    textbox.insert("end", extra)
    textbox.see("end")


# --- 作答流程 ---
def _set_buttons(enabled):
    state = tkinter.NORMAL if enabled else tkinter.DISABLED
    selection_capture_button.configure(state=state)
    manual_capture_button.configure(state=state)
    repeat_button.configure(state=state)


def start_capture(bbox):
    """截图 -> 建记录 -> 第 1 次回答。"""
    global last_image, current_record, attempts_done, model_response_text
    try:
        image = ImageGrab.grab(bbox=bbox, all_screens=True)
    except Exception as exc:
        status_label.configure(text=f"截图失败：{exc}")
        return

    last_image = image
    current_record = history.start_record(image)
    attempts_done = 0
    model_response_text = ""
    update_textbox_content(result_text, "")
    copy_result_button.configure(state=tkinter.DISABLED)
    _begin_attempts(1)


def _begin_attempts(count):
    global pending_attempts, is_processing
    if last_image is None or current_record is None:
        status_label.configure(text="还没有截图，先框选一次。")
        return
    if is_processing:
        status_label.configure(text="上一次回答还在进行中…")
        return
    is_processing = True
    pending_attempts = max(1, int(count))
    _set_buttons(False)
    _start_next_attempt()


def _start_next_attempt():
    global pending_attempts, attempts_done
    if pending_attempts <= 0:
        _finish_attempts()
        return
    pending_attempts -= 1
    attempts_done += 1
    n = attempts_done
    repeat = n > 1
    temperature = 0.2 if n == 1 else 0.7

    if n > 1:
        append_textbox_content(result_text, f"\n───── 第 {n} 次 ─────\n")
    else:
        update_textbox_content(result_text, "")
    status_label.configure(text=f"第 {n} 次回答中…")

    threading.Thread(
        target=_attempt_worker,
        args=(last_image, current_record, question_entry.get(), n, temperature, repeat),
        daemon=True,
    ).start()


def _attempt_worker(image, record, extra, n, temperature, repeat):
    """后台线程：请求模型 -> 写记录 -> 回报 UI。"""
    started = time.time()
    try:
        answer = client.ask(
            image,
            extra=extra,
            on_token=lambda piece: ui_queue.put(("append", piece)),
            temperature=temperature,
            repeat=repeat,
        )
        elapsed = time.time() - started
        history.append_attempt(
            record,
            answer=answer,
            elapsed=elapsed,
            question=build_user_prompt(extra, repeat=repeat),
            temperature=temperature,
        )
        ui_queue.put(("attempt_done", (answer, elapsed, n, None)))
    except Exception as exc:
        elapsed = time.time() - started
        message = f"{type(exc).__name__}: {exc}"
        try:
            history.append_attempt(
                record,
                answer="",
                elapsed=elapsed,
                question=build_user_prompt(extra, repeat=repeat),
                temperature=temperature,
                error=message,
            )
        except Exception:
            pass
        ui_queue.put(("attempt_done", ("", elapsed, n, message)))


def _finish_attempts(error=None):
    global is_processing
    is_processing = False
    _set_buttons(True)
    copy_result_button.configure(
        state=tkinter.NORMAL if model_response_text else tkinter.DISABLED
    )
    if error:
        status_label.configure(text=f"失败：{error}")
        return
    if current_record:
        try:
            where = os.path.relpath(current_record["folder"], APP_DIR)
        except ValueError:      # 记录目录在别的盘符上
            where = current_record["folder"]
    else:
        where = ""
    status_label.configure(text=f"完成 · 共 {attempts_done} 次 · {where}")


def _pump_ui():
    global model_response_text, pending_attempts
    try:
        while True:
            kind, payload = ui_queue.get_nowait()
            if kind == "append":
                append_textbox_content(result_text, payload)
            elif kind == "attempt_done":
                answer, _elapsed, n, error = payload
                if error:
                    append_textbox_content(result_text, f"\n[第 {n} 次失败] {error}\n")
                    pending_attempts = 0
                    _finish_attempts(error=error)
                else:
                    model_response_text = answer
                    _start_next_attempt()
            elif kind == "models":
                _apply_model_choices(*payload)
            elif kind == "hotkey":
                if payload == "capture":
                    action_capture_by_selection()
                elif payload == "repeat":
                    action_repeat()
                elif payload == "cancel":
                    cancel_event.set()
    except queue.Empty:
        pass
    app.after(60, _pump_ui)


# --- 按钮回调 ---
def action_capture_by_selection():
    if is_processing:
        status_label.configure(text="上一次回答还在进行中…")
        return
    bbox = get_screenshot_area_by_selection()
    if bbox:
        start_capture(bbox)


def action_capture_by_manual_coords():
    if is_processing:
        status_label.configure(text="上一次回答还在进行中…")
        return
    try:
        values = [
            manual_x1_entry.get(),
            manual_y1_entry.get(),
            manual_x2_entry.get(),
            manual_y2_entry.get(),
        ]
        if not all(values):
            status_label.configure(text="四个坐标都要填。")
            return
        x1, y1, x2, y2 = (int(v) for v in values)
    except ValueError:
        status_label.configure(text="坐标必须是整数。")
        return

    left, top = min(x1, x2), min(y1, y2)
    right, bottom = max(x1, x2), max(y1, y2)
    if not (right > left and bottom > top):
        status_label.configure(text="区域无效（宽高必须大于 0）。")
        return

    app.withdraw()
    time.sleep(0.3)
    start_capture((left, top, right, bottom))
    app.deiconify()
    app.attributes("-topmost", True)


def action_repeat():
    if is_processing:
        status_label.configure(text="上一次回答还在进行中…")
        return
    if last_image is None:
        status_label.configure(text="还没有截图，先框选一次。")
        return
    count = int(repeat_count_menu.get() or 1)
    _begin_attempts(count)


def perform_copy_result():
    if model_response_text:
        try:
            pyperclip.copy(model_response_text)
            status_label.configure(text="最后一次回答已复制。")
        except Exception as e:
            status_label.configure(text=f"剪贴板错误：{e}")
            print(f"Clipboard copy error: {e}")
    else:
        status_label.configure(text="没有可复制的结果。")


def open_history_html():
    if not os.path.exists(history.index_path):
        history.rebuild_index()
    os.startfile(history.index_path)


def open_history_dir():
    os.makedirs(history.root, exist_ok=True)
    os.startfile(history.root)


def open_settings():
    settings_win.deiconify()
    settings_win.lift()
    settings_win.attributes("-topmost", True)
    settings_win.focus_set()
    refresh_model_menu()   # 每次打开都刷一遍模型列表


# --- 设置 ---
def _on_text_focus_in(_event):
    global text_input_focused
    text_input_focused = True


def _on_text_focus_out(_event):
    global text_input_focused
    text_input_focused = False


def _refresh_hotkey_labels():
    selection_capture_button.configure(
        text=f"框选截图  {cfg['capture_hotkey']}"
    )
    repeat_button.configure(text=f"重答  {cfg['repeat_hotkey'].upper()}")


def _save_repeat_count(value):
    cfg["repeat_count"] = int(value)
    settings.save(cfg)


def apply_hotkeys():
    """校验并立即生效新的热键，写回 config.json。"""
    bindings = {
        "capture": hotkey_capture_entry.get(),
        "repeat": hotkey_repeat_entry.get(),
        "cancel": "esc",
    }
    try:
        hotkey_manager.bind(bindings)
    except ValueError as exc:
        status_label.configure(text=f"热键无效：{exc}")
        return False

    cfg["capture_hotkey"] = canonical(bindings["capture"])
    cfg["repeat_hotkey"] = canonical(bindings["repeat"])
    cfg["hotkey_scope"] = "app" if scope_menu.get() == "仅本应用" else "global"
    settings.save(cfg)
    hotkey_manager.start()
    _refresh_hotkey_labels()
    scope_text = "仅本应用" if cfg["hotkey_scope"] == "app" else "系统全局"
    status_label.configure(
        text=f"热键：截图 {cfg['capture_hotkey']} · 重答 {cfg['repeat_hotkey']} · {scope_text}"
    )
    return True


# --- GUI ---
ctk.set_appearance_mode("System")
ctk.set_default_color_theme("blue")

app = ctk.CTk()
app.title("QAMaster2")
app.geometry("400x400")
app.minsize(380, 360)

_HEADLESS = "--selftest" in sys.argv or "--layout-probe" in sys.argv
if _HEADLESS:
    app.withdraw()          # 自检/量尺寸：不显示窗口
else:
    app.attributes("-topmost", True)

# 标题行：名称 · 模型 · 设置
header = ctk.CTkFrame(app, fg_color="transparent")
header.pack(fill="x", padx=10, pady=(8, 2))
ctk.CTkLabel(master=header, text="QAMaster2", font=FONT_TITLE).pack(side=tkinter.LEFT)
ctk.CTkButton(
    master=header,
    text="设置",
    command=open_settings,
    width=48,
    height=24,
    font=FONT_SMALL,
    fg_color=NEUTRAL_FG,
    text_color=NEUTRAL_TEXT,
    hover_color=NEUTRAL_HOVER,
).pack(side=tkinter.RIGHT)
header_model_label = ctk.CTkLabel(
    master=header,
    text=f"LM Studio · {MODEL_NAME}",
    font=FONT_SMALL,
    text_color=GREY,
)
header_model_label.pack(side=tkinter.RIGHT, padx=(0, 8))

# 主体
body = ctk.CTkFrame(app, fg_color="transparent")
body.pack(fill="both", expand=True, padx=10, pady=(0, 8))
body.grid_columnconfigure(0, weight=1)
body.grid_rowconfigure(3, weight=1)

# 第 0 行：工具栏
toolbar = ctk.CTkFrame(master=body, fg_color="transparent")
toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 4))
toolbar.grid_columnconfigure(0, weight=1)

selection_capture_button = ctk.CTkButton(
    master=toolbar,
    text=f"框选截图  {cfg['capture_hotkey']}",
    command=action_capture_by_selection,
    height=30,
    font=FONT_BODY,
)
selection_capture_button.grid(row=0, column=0, sticky="ew")

repeat_button = ctk.CTkButton(
    master=toolbar,
    text=f"重答  {cfg['repeat_hotkey'].upper()}",
    command=action_repeat,
    width=88,
    height=30,
    font=FONT_BODY,
    fg_color=NEUTRAL_FG,
    text_color=NEUTRAL_TEXT,
    hover_color=NEUTRAL_HOVER,
)
repeat_button.grid(row=0, column=1, padx=(6, 0))

repeat_count_menu = ctk.CTkOptionMenu(
    master=toolbar,
    values=["1", "2", "3", "4", "5"],
    width=50,
    height=30,
    font=FONT_BODY,
    fg_color=NEUTRAL_FG,
    text_color=NEUTRAL_TEXT,
    button_color=("gray75", "gray30"),
    button_hover_color=("gray68", "gray38"),
    command=_save_repeat_count,
)
repeat_count_menu.set(str(min(max(int(cfg.get("repeat_count", 1)), 1), 5)))
repeat_count_menu.grid(row=0, column=2, padx=(4, 0))

# 第 1 行：补充要求
question_row = ctk.CTkFrame(master=body, fg_color="transparent")
question_row.grid(row=1, column=0, sticky="ew", pady=(0, 4))
question_row.grid_columnconfigure(1, weight=1)
ctk.CTkLabel(master=question_row, text="补充", font=FONT_SMALL, width=30, text_color=GREY).grid(
    row=0, column=0, sticky="w"
)
question_entry = ctk.CTkEntry(
    master=question_row,
    height=28,
    font=FONT_BODY,
    placeholder_text="可选，如：第 2 题只给答案；这是多选题",
)
question_entry.grid(row=0, column=1, sticky="ew")

# 第 2 行：回答区标题
result_head = ctk.CTkFrame(master=body, fg_color="transparent")
result_head.grid(row=2, column=0, sticky="ew")
ctk.CTkLabel(
    master=result_head, text="回答", font=FONT_SMALL, text_color=GREY
).pack(side=tkinter.LEFT)
ctk.CTkLabel(
    master=result_head,
    text="选择题给字母 · 简答题给结论",
    font=FONT_SMALL,
    text_color=FAINT,
).pack(side=tkinter.RIGHT)

# 第 3 行：回答正文
result_text = ctk.CTkTextbox(
    master=body,
    height=150,
    wrap="word",
    font=FONT_BODY,
    corner_radius=4,
    border_width=1,
    border_color=("gray80", "gray30"),
)
result_text.grid(row=3, column=0, sticky="nsew", pady=(2, 2))
update_textbox_content(result_text, "等待截图…")

# 第 4 行：状态
status_label = ctk.CTkLabel(
    master=body,
    text="准备中…",
    font=FONT_SMALL,
    text_color=GREY,
    anchor="w",
    wraplength=480,
    justify="left",
)
status_label.grid(row=4, column=0, sticky="ew", pady=(0, 2))

# 第 5 行：结果操作
result_actions = ctk.CTkFrame(master=body, fg_color="transparent")
result_actions.grid(row=5, column=0, sticky="ew")
for column in range(3):
    result_actions.grid_columnconfigure(column, weight=1)

copy_result_button = ctk.CTkButton(
    master=result_actions,
    text="复制",
    command=perform_copy_result,
    width=60,
    height=26,
    font=FONT_BODY,
    fg_color=NEUTRAL_FG,
    text_color=NEUTRAL_TEXT,
    hover_color=NEUTRAL_HOVER,
    state=tkinter.DISABLED,
)
copy_result_button.grid(row=0, column=0, sticky="ew", padx=(0, 4))

open_html_button = ctk.CTkButton(
    master=result_actions,
    text="记录 HTML",
    command=open_history_html,
    width=60,
    height=26,
    font=FONT_BODY,
    fg_color=NEUTRAL_FG,
    text_color=NEUTRAL_TEXT,
    hover_color=NEUTRAL_HOVER,
)
open_html_button.grid(row=0, column=1, sticky="ew", padx=4)

open_dir_button = ctk.CTkButton(
    master=result_actions,
    text="记录目录",
    command=open_history_dir,
    width=60,
    height=26,
    font=FONT_BODY,
    fg_color=NEUTRAL_FG,
    text_color=NEUTRAL_TEXT,
    hover_color=NEUTRAL_HOVER,
)
open_dir_button.grid(row=0, column=2, sticky="ew", padx=(4, 0))

# --- 设置窗（独立窗口，默认隐藏） ---
settings_win = ctk.CTkToplevel(app)
settings_win.title("QAMaster2 设置")
settings_win.geometry("420x470")
settings_win.minsize(400, 450)
settings_win.withdraw()
settings_win.transient(app)
settings_win.protocol("WM_DELETE_WINDOW", settings_win.withdraw)

settings_body = ctk.CTkFrame(settings_win, fg_color="transparent")
settings_body.pack(fill="both", expand=True, padx=12, pady=10)
settings_body.grid_columnconfigure(0, weight=1)

# 模型
MODEL_AUTO = "自动（用内置默认）"


def _model_choices(probe=True):
    """返回 (下拉选项列表, 当前应显示的选项, 拉到的模型列表)。

    probe=False 时不联网，只把当前选择放进选项，避免启动时被服务卡 5 秒。
    """
    models = []
    if probe:
        try:
            details = {m.get("id"): m for m in client.list_models_detail()}
            for mid in client.list_models():
                if (details.get(mid) or {}).get("type") == "embeddings":
                    continue          # 向量模型不能答题，不列出来
                models.append(mid)
        except Exception:
            models = []
    current = cfg.get("model") or ""
    if not current:
        shown = MODEL_AUTO
    elif current in models:
        shown = current
    else:
        resolved = resolve_model(current, models) if models else None
        if resolved:
            shown = resolved
        elif not probe:
            shown = current          # 还没探测，先把配置值摆出来
            models = [current]
        else:
            shown = MODEL_AUTO
    choices = [MODEL_AUTO] + models
    return choices, shown, models


def _apply_model_choices(choices, shown, models, note=""):
    """UI 线程：把探测结果填进下拉框。"""
    model_menu.configure(values=choices)
    model_menu.set(shown)
    if note:
        model_hint_label.configure(text=note)
    elif models:
        model_hint_label.configure(text=f"已读取 {len(models)} 个模型。")
    else:
        model_hint_label.configure(text="没读到模型列表：确认 LM Studio 本地服务已启动。")


def refresh_model_menu():
    """后台拉 LM Studio 模型列表，回到 UI 线程再填下拉框。"""
    model_hint_label.configure(text="正在读取模型列表…")

    def work():
        choices, shown, models = _model_choices()
        ui_queue.put(("models", (choices, shown, models)))

    threading.Thread(target=work, daemon=True).start()


def apply_model_choice(choice=None):
    """把下拉框选的模型写进 config.json 并立即切换。"""
    value = choice or model_menu.get()
    cfg["model"] = "" if value == MODEL_AUTO else value
    settings.save(cfg)

    target = cfg["model"] or MODEL_NAME
    client.requested_model = target
    client.model = target
    ok, message = client.check()
    if ok:
        history.model = client.model
        header_model_label.configure(text=f"LM Studio · {client.model}")
        about_model_label.configure(
            text=f"模型 {client.model} · 服务 {BASE_URL}\n"
                 "本地推理；截图与回答只存本机 log/ 目录。"
        )
        status_label.configure(text=f"已切换模型：{client.model}")
        if value == MODEL_AUTO:
            model_menu.set(MODEL_AUTO)
            model_hint_label.configure(
                text=f"自动 → 实际用 {client.model}；下次启动仍回到默认。"
            )
        else:
            values = list(model_menu.cget("values"))
            if client.model not in values:      # set() 只接受列表内的值
                values.append(client.model)
                model_menu.configure(values=values)
            model_menu.set(client.model)
            model_hint_label.configure(text=f"已保存，下次启动继续用 {client.model}。")
    else:
        status_label.configure(text=message)
        model_hint_label.configure(text=message)


model_frame = ctk.CTkFrame(master=settings_body, fg_color="transparent")
model_frame.grid(row=0, column=0, sticky="ew", pady=(0, 8))
ctk.CTkLabel(master=model_frame, text="模型", font=FONT_SMALL, text_color=GREY).pack(anchor="w")

_choices, _shown, _models = _model_choices(probe=False)
model_row = ctk.CTkFrame(master=model_frame, fg_color="transparent")
model_row.pack(fill="x", pady=(2, 0))
model_menu = ctk.CTkOptionMenu(
    master=model_row, values=_choices, width=250, height=28, font=FONT_BODY,
    dynamic_resizing=False,
)
model_menu.set(_shown)
model_menu.pack(side=tkinter.LEFT)
ctk.CTkButton(
    master=model_row,
    text="刷新",
    command=lambda: refresh_model_menu(),
    width=48,
    height=28,
    font=FONT_BODY,
    fg_color=NEUTRAL_FG,
    text_color=NEUTRAL_TEXT,
    hover_color=NEUTRAL_HOVER,
).pack(side=tkinter.LEFT, padx=(8, 0))
ctk.CTkButton(
    master=model_row,
    text="应用",
    command=lambda: apply_model_choice(),
    width=48,
    height=28,
    font=FONT_BODY,
).pack(side=tkinter.LEFT, padx=(4, 0))

model_hint_label = ctk.CTkLabel(
    master=model_frame,
    text="留「自动」即用内置默认模型；列表里没想要的，先在 LM Studio 下载。",
    font=FONT_SMALL,
    text_color=FAINT,
    wraplength=390,
    justify="left",
)
model_hint_label.pack(anchor="w", pady=(4, 0))

# 快捷键
hotkey_frame = ctk.CTkFrame(master=settings_body, fg_color="transparent")
hotkey_frame.grid(row=1, column=0, sticky="ew", pady=(0, 8))
ctk.CTkLabel(master=hotkey_frame, text="快捷键", font=FONT_SMALL, text_color=GREY).pack(anchor="w")

hotkey_row = ctk.CTkFrame(master=hotkey_frame, fg_color="transparent")
hotkey_row.pack(fill="x", pady=(2, 0))
ctk.CTkLabel(master=hotkey_row, text="截图", font=FONT_SMALL).pack(side=tkinter.LEFT)
hotkey_capture_entry = ctk.CTkEntry(master=hotkey_row, width=64, height=28, font=FONT_BODY)
hotkey_capture_entry.insert(0, cfg["capture_hotkey"])
hotkey_capture_entry.pack(side=tkinter.LEFT, padx=(4, 12))
ctk.CTkLabel(master=hotkey_row, text="重答", font=FONT_SMALL).pack(side=tkinter.LEFT)
hotkey_repeat_entry = ctk.CTkEntry(master=hotkey_row, width=64, height=28, font=FONT_BODY)
hotkey_repeat_entry.insert(0, cfg["repeat_hotkey"])
hotkey_repeat_entry.pack(side=tkinter.LEFT, padx=(4, 12))
scope_menu = ctk.CTkOptionMenu(
    master=hotkey_row, values=["仅本应用", "全局"], width=92, height=28, font=FONT_BODY
)
scope_menu.set("仅本应用" if cfg.get("hotkey_scope") == "app" else "全局")
scope_menu.pack(side=tkinter.LEFT)
save_hotkeys_button = ctk.CTkButton(
    master=hotkey_row, text="保存", command=apply_hotkeys, width=56, height=28, font=FONT_BODY
)
save_hotkeys_button.pack(side=tkinter.LEFT, padx=(8, 0))

ctk.CTkLabel(
    master=hotkey_frame,
    text="单键在「全局」下会在任何软件里触发；输入框有焦点时热键自动暂停。",
    font=FONT_SMALL,
    text_color=FAINT,
    wraplength=470,
    justify="left",
).pack(anchor="w", pady=(4, 0))

# 手动坐标
coords_frame = ctk.CTkFrame(master=settings_body, fg_color="transparent")
coords_frame.grid(row=2, column=0, sticky="ew", pady=(0, 8))
ctk.CTkLabel(master=coords_frame, text="手动坐标截图", font=FONT_SMALL, text_color=GREY).pack(anchor="w")

manual_row = ctk.CTkFrame(master=coords_frame, fg_color="transparent")
manual_row.pack(fill="x", pady=(2, 0))
_entries = []
for index, placeholder in enumerate(["x1", "y1", "x2", "y2"]):
    entry = ctk.CTkEntry(
        master=manual_row, width=56, height=28, font=FONT_BODY, placeholder_text=placeholder
    )
    entry.pack(side=tkinter.LEFT, padx=(0 if index == 0 else 4, 0))
    _entries.append(entry)
manual_x1_entry, manual_y1_entry, manual_x2_entry, manual_y2_entry = _entries
manual_capture_button = ctk.CTkButton(
    master=manual_row,
    text="截图并作答",
    command=action_capture_by_manual_coords,
    width=88,
    height=28,
    font=FONT_BODY,
    fg_color=NEUTRAL_FG,
    text_color=NEUTRAL_TEXT,
    hover_color=NEUTRAL_HOVER,
)
manual_capture_button.pack(side=tkinter.LEFT, padx=(8, 0))

# 记录
record_frame = ctk.CTkFrame(master=settings_body, fg_color="transparent")
record_frame.grid(row=3, column=0, sticky="ew", pady=(0, 8))
ctk.CTkLabel(master=record_frame, text="记录", font=FONT_SMALL, text_color=GREY).pack(anchor="w")
record_row = ctk.CTkFrame(master=record_frame, fg_color="transparent")
record_row.pack(fill="x", pady=(2, 0))
try:
    _log_display = os.path.relpath(history.root, APP_DIR)
except ValueError:
    _log_display = history.root
ctk.CTkLabel(master=record_row, text=f"{_log_display}/", font=FONT_BODY).pack(side=tkinter.LEFT)
ctk.CTkButton(
    master=record_row,
    text="打开目录",
    command=open_history_dir,
    width=76,
    height=28,
    font=FONT_BODY,
    fg_color=NEUTRAL_FG,
    text_color=NEUTRAL_TEXT,
    hover_color=NEUTRAL_HOVER,
).pack(side=tkinter.LEFT, padx=(10, 0))
ctk.CTkButton(
    master=record_row,
    text="打开 HTML",
    command=open_history_html,
    width=76,
    height=28,
    font=FONT_BODY,
    fg_color=NEUTRAL_FG,
    text_color=NEUTRAL_TEXT,
    hover_color=NEUTRAL_HOVER,
).pack(side=tkinter.LEFT, padx=(8, 0))

# 鼠标
mouse_frame = ctk.CTkFrame(master=settings_body, fg_color="transparent")
mouse_frame.grid(row=4, column=0, sticky="ew", pady=(0, 8))
ctk.CTkLabel(master=mouse_frame, text="鼠标", font=FONT_SMALL, text_color=GREY).pack(anchor="w")
mouse_row = ctk.CTkFrame(master=mouse_frame, fg_color="transparent")
mouse_row.pack(fill="x", pady=(2, 0))
coords_toggle_button = ctk.CTkButton(
    master=mouse_row,
    text="显示坐标",
    command=toggle_mouse_coords_display,
    width=76,
    height=28,
    font=FONT_BODY,
    fg_color=NEUTRAL_FG,
    text_color=NEUTRAL_TEXT,
    hover_color=NEUTRAL_HOVER,
)
coords_toggle_button.pack(side=tkinter.LEFT)
mouse_coords_label = ctk.CTkLabel(master=mouse_row, text="off", font=FONT_BODY)
mouse_coords_label.pack(side=tkinter.LEFT, padx=(10, 0))

# 关于
about_model_label = ctk.CTkLabel(
    master=settings_body,
    text=f"模型 {MODEL_NAME} · 服务 {BASE_URL}\n本地推理；截图与回答只存本机 log/ 目录。",
    font=FONT_SMALL,
    text_color=FAINT,
    justify="left",
    anchor="w",
)
about_model_label.grid(row=5, column=0, sticky="ew", pady=(6, 0))

show_mouse_coords_active = False
mouse_coord_update_id = None

# 输入框聚焦时暂停热键，避免打字误触发
for widget in (question_entry, hotkey_capture_entry, hotkey_repeat_entry, result_text,
               manual_x1_entry, manual_y1_entry, manual_x2_entry, manual_y2_entry):
    widget.bind("<FocusIn>", _on_text_focus_in)
    widget.bind("<FocusOut>", _on_text_focus_out)


# --- 生命周期 ---
def _on_close():
    hotkey_manager.stop()
    app.destroy()


def main():
    ok, message = client.check()
    status_label.configure(text=message)
    if ok:
        # check() 会把配置里的模型名解析成 LM Studio 真实 id，界面与记录同步过去
        history.model = client.model
        header_model_label.configure(text=f"LM Studio · {client.model}")
        about_model_label.configure(
            text=f"模型 {client.model} · 服务 {BASE_URL}\n"
                 "本地推理；截图与回答只存本机 log/ 目录。"
        )
        try:
            history.rebuild_index()
        except Exception:
            pass
    else:
        update_textbox_content(
            result_text,
            message + "\n\n请先在 LM Studio 中启动本地服务并加载模型。",
        )
        _set_buttons(False)
        copy_result_button.configure(state=tkinter.DISABLED)

    apply_hotkeys()
    app.after(60, _pump_ui)
    app.mainloop()


def _selftest():
    """隐藏窗口跑一遍：截图 -> 两次回答 -> 记录 -> HTML。不显示窗口。"""
    image = Image.new("RGB", (700, 400), "white")
    draw = ImageDraw.Draw(image)
    draw.text((40, 60), "1. Which number is prime?", fill="black")
    draw.text((40, 120), "A. 4    B. 6    C. 7    D. 9", fill="black")

    def step1():
        global last_image, current_record, attempts_done, model_response_text
        last_image = image
        current_record = history.start_record(image, note="selftest")
        attempts_done = 0
        model_response_text = ""
        update_textbox_content(result_text, "")
        _begin_attempts(2)   # 第 1 次 + 1 次重答

    deadline = time.time() + 240

    def wait_done():
        if not is_processing and attempts_done >= 2 and model_response_text:
            with open(os.path.join(current_record["folder"], "meta.json"), encoding="utf-8") as fh:
                meta = json.load(fh)
            print("SELFTEST_ATTEMPTS", len(meta["attempts"]), flush=True)
            print("SELFTEST_INDEX", os.path.exists(history.index_path), flush=True)
            print("SELFTEST_ANSWER", model_response_text[:100].replace("\n", " "), flush=True)
            print("SELFTEST_OK", flush=True)
            app.after(200, app.destroy)
            return
        if time.time() > deadline:
            print("SELFTEST_TIMEOUT", flush=True)
            app.destroy()
            return
        app.after(300, wait_done)

    app.after(60, _pump_ui)
    app.after(400, step1)
    app.after(900, wait_done)
    app.mainloop()


def _layout_probe():
    """隐藏窗口量一遍各区块请求尺寸，用于确认不滚动、不裁切。"""
    app.withdraw()
    app.update_idletasks()
    print("PROBE_WINDOW", app.winfo_reqwidth(), app.winfo_reqheight(), flush=True)
    for name, widget in [
        ("body", body),
        ("toolbar", toolbar),
        ("question_row", question_row),
        ("result_text", result_text),
        ("status", status_label),
        ("actions", result_actions),
        ("settings_win", settings_win),
    ]:
        print(f"  {name}: {widget.winfo_reqwidth()}x{widget.winfo_reqheight()}", flush=True)
    app.destroy()


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
    elif "--layout-probe" in sys.argv:
        _layout_probe()
    else:
        app.protocol("WM_DELETE_WINDOW", _on_close)
        main()
