"""全局快捷键：pynput 监听 + 可自定义组合键。

支持单键（如 "`"）、组合键（如 "ctrl+shift+a"）、功能键（如 "f2"）。
应用内可随时改键，无需重启。

注意：中文输入法下符号键的 char 可能变化（如 ` 变成 ·），
因此符号主键同时按虚拟键码匹配（vk192 = `）。
"""

import os
import re
import threading

import pynput.keyboard as kb

try:  # 仅 Windows 需要判断前台窗口
    from ctypes import byref, windll, wintypes

    _HAS_WIN = True
except Exception:  # pragma: no cover
    _HAS_WIN = False

MOD_ORDER = ["ctrl", "shift", "alt", "win"]

ALIASES = {
    "control": "ctrl",
    "ctl": "ctrl",
    "option": "alt",
    "opt": "alt",
    "cmd": "win",
    "super": "win",
    "meta": "win",
    "windows": "win",
    "escape": "esc",
    "return": "enter",
    "pgup": "page_up",
    "pgdn": "page_down",
}

# 常见符号键的虚拟键码（US 布局），用于输入法吞掉 char 时的兜底匹配
SYMBOL_TO_VK = {
    "`": 192,
    "-": 189,
    "=": 187,
    "[": 219,
    "]": 221,
    "\\": 220,
    ";": 186,
    "'": 222,
    ",": 188,
    ".": 190,
    "/": 191,
}


def canonical(combo: str) -> str:
    """把用户输入的快捷键规范化为 "ctrl+shift+a" 形式。"""
    if not isinstance(combo, str) or not combo.strip():
        raise ValueError("快捷键不能为空")
    parts = [p.strip() for p in re.split(r"\+", combo.strip().lower()) if p.strip()]
    if not parts:
        raise ValueError("快捷键不能为空")

    mods, mains = [], []
    for part in parts:
        part = ALIASES.get(part.strip("<>"), part.strip("<>"))
        if part in MOD_ORDER:
            mods.append(part)
        else:
            mains.append(part)

    if len(mains) != 1:
        raise ValueError(f"快捷键 {combo!r} 只能有一个主键（如 ctrl+a、`、f2）")
    if len(set(mods)) != len(mods):
        raise ValueError(f"快捷键 {combo!r} 修饰键重复")
    ordered = [m for m in MOD_ORDER if m in mods]
    return "+".join(ordered + mains)


def _key_tokens(key) -> set:
    """把 pynput 按键转成可比较的 token 集合（char 与虚拟键码都收）。"""
    tokens = set()
    if isinstance(key, kb.KeyCode):
        if key.char:
            tokens.add(key.char.lower())
        if key.vk is not None:
            tokens.add(f"vk{key.vk}")
        return tokens
    name = key.name
    if name.endswith("_l") or name.endswith("_r"):
        name = name[:-2]
    if name == "cmd":
        name = "win"
    tokens.add(name)
    return tokens


def _main_tokens(main: str) -> set:
    """主键对应的匹配 token 集合（符号键加虚拟键码兜底）。"""
    tokens = {main}
    vk = SYMBOL_TO_VK.get(main)
    if vk is not None:
        tokens.add(f"vk{vk}")
    return tokens


def is_own_app_foreground() -> bool:
    """当前前台窗口是否属于本进程（用于「仅应用内」热键范围）。"""
    if not _HAS_WIN:
        return True
    try:
        hwnd = windll.user32.GetForegroundWindow()
        if not hwnd:
            return False
        pid = wintypes.DWORD()
        windll.user32.GetWindowThreadProcessId(hwnd, byref(pid))
        return pid.value == os.getpid()
    except Exception:
        return True


class HotkeyManager:
    """极简热键管理器：注册、改键、启停；触发时回调 on_trigger(name)。"""

    def __init__(self, on_trigger, should_fire=None):
        self._on_trigger = on_trigger
        self._should_fire = should_fire or (lambda name: True)
        self._bindings = {}  # canonical -> name
        self._pressed = set()
        self._fired = set()
        self._lock = threading.Lock()
        self._listener = None

    def bind(self, bindings: dict) -> None:
        """bindings: {name: combo}。无效或重复时抛 ValueError，且不改动现有绑定。"""
        mapping = {}
        for name, combo in bindings.items():
            canon = canonical(combo)
            if canon in mapping:
                raise ValueError(f"快捷键 {combo!r} 被重复占用")
            mapping[canon] = name
        with self._lock:
            self._bindings = mapping
            self._fired.clear()

    def start(self) -> None:
        if self._listener is not None:
            return
        self._listener = kb.Listener(on_press=self._on_press, on_release=self._on_release)
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        if self._listener is not None:
            try:
                self._listener.stop()
            finally:
                self._listener = None

    # --- 内部 ---
    def _on_press(self, key) -> None:
        try:
            tokens = _key_tokens(key)
        except Exception:
            return
        if not tokens:
            return
        with self._lock:
            self._pressed |= tokens
            for canon, name in self._bindings.items():
                parts = canon.split("+")
                main_tokens = _main_tokens(parts[-1])
                if not (main_tokens & tokens) or canon in self._fired:
                    continue
                # 修饰键必须都按着；主键只需 char 或 vk 任一匹配
                if set(parts[:-1]) <= self._pressed:
                    self._fired.add(canon)
                    try:
                        if self._should_fire(name):
                            self._on_trigger(name)
                    except Exception:
                        pass

    def _on_release(self, key) -> None:
        try:
            tokens = _key_tokens(key)
        except Exception:
            return
        if not tokens:
            return
        with self._lock:
            self._pressed -= tokens
            for canon in list(self._fired):
                if _main_tokens(canon.split("+")[-1]) & tokens:
                    self._fired.discard(canon)
