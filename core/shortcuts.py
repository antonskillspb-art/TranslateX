"""Global shortcut defaults, migration and parsing of Windows key combinations."""
from typing import Tuple

HOTKEY_DEFAULTS = {
    "hotkey_select": "ctrl+alt+f8",
    "hotkey_toggle": "ctrl+alt+f9",
    "hotkey_pause": "",
    "hotkey_copy": "ctrl+alt+f10",
    "hotkey_fullscreen": "",
}

HOTKEY_PROFILE = "3"

# An old profile can contain just the two bindings originally shipped in
# config.ini, or all five after a visit to Settings. Preserve custom choices.
_LEGACY_DEFAULTS = {
    "hotkey_select": "ctrl+shift+t",
    "hotkey_toggle": "ctrl+shift+p",
    "hotkey_pause": "ctrl+shift+space",
    "hotkey_copy": "ctrl+shift+c",
    "hotkey_fullscreen": "ctrl+shift+f",
}


def migrate_hotkeys(config):
    if not config.has_section("general"):
        config.add_section("general")
    settings = config["general"]
    profile = settings.get("hotkey_profile", "").strip()
    if profile == HOTKEY_PROFILE:
        return
    if not profile:
        for key, old in _LEGACY_DEFAULTS.items():
            if settings.get(key, "").strip().lower() == old:
                settings[key] = ""
    # Profile 2 shipped start/stop and copy without a shortcut; give them the
    # new defaults unless the user already uses that combination elsewhere.
    for key, default in HOTKEY_DEFAULTS.items():
        if settings.get(key, "").strip() or not default:
            continue
        taken = {_combo(settings.get(other, "")) for other in HOTKEY_DEFAULTS if other != key}
        if _combo(default) not in taken:
            settings[key] = default
    settings["hotkey_profile"] = HOTKEY_PROFILE


def _combo(text):
    try:
        return parse_hotkey(text)
    except ValueError:
        return None


MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008

_MODIFIERS = {
    "ctrl": MOD_CONTROL, "control": MOD_CONTROL,
    "shift": MOD_SHIFT,
    "alt": MOD_ALT,
    "win": MOD_WIN, "windows": MOD_WIN, "cmd": MOD_WIN,
}

_NAMED_KEYS = {
    "space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09,
    "esc": 0x1B, "escape": 0x1B, "backspace": 0x08,
    "insert": 0x2D, "ins": 0x2D, "delete": 0x2E, "del": 0x2E,
    "home": 0x24, "end": 0x23,
    "pageup": 0x21, "page up": 0x21, "pgup": 0x21,
    "pagedown": 0x22, "page down": 0x22, "pgdn": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "pause": 0x13, "print screen": 0x2C, "printscreen": 0x2C, "prtsc": 0x2C,
    "plus": 0xBB, "minus": 0xBD, "-": 0xBD, "_": 0xBD,
}


def parse_hotkey(text: str) -> Tuple[int, int]:
    """
    'ctrl+shift+t' → (modifiers, virtual_key). Формат прежний (как у
    библиотеки keyboard): сегменты через '+', регистр и пробелы не важны.
    Бросает ValueError с понятным описанием, если строку разобрать нельзя.
    """
    parts = [p.strip().lower() for p in (text or "").split("+")]
    if not parts or any(not p for p in parts):
        raise ValueError("пустое сочетание или лишний '+'")
    mods = 0
    vk = None
    for part in parts:
        if part in _MODIFIERS:
            mods |= _MODIFIERS[part]
            continue
        if vk is not None:
            raise ValueError("в сочетании может быть только одна основная клавиша")
        if len(part) == 1 and part.isascii() and part.isalnum():
            vk = ord(part.upper())  # VK-коды 0-9 и A-Z совпадают с ASCII
        elif part[0] == "f" and part[1:].isdigit() and 1 <= int(part[1:]) <= 24:
            vk = 0x70 + int(part[1:]) - 1
        elif part in _NAMED_KEYS:
            vk = _NAMED_KEYS[part]
        else:
            raise ValueError(f"неизвестная клавиша '{part}'")
    if vk is None:
        raise ValueError("нет основной клавиши (только модификаторы)")
    if not mods and not (0x70 <= vk <= 0x87):
        # Одиночная буква/цифра как глобальный хоткей сделала бы
        # невозможным её набор в любой программе.
        raise ValueError("нужен модификатор (ctrl/alt/shift/win)")
    return mods, vk


_KEY_NAMES = {
    0x20: "space", 0x0D: "enter", 0x09: "tab", 0x1B: "esc", 0x08: "backspace",
    0x2D: "insert", 0x2E: "delete", 0x24: "home", 0x23: "end",
    0x21: "pageup", 0x22: "pagedown",
    0x25: "left", 0x26: "up", 0x27: "right", 0x28: "down",
    0x13: "pause", 0x2C: "printscreen", 0xBB: "plus", 0xBD: "minus",
}


def format_hotkey(mods: int, vk: int) -> str:
    """(modifiers, virtual_key) → 'ctrl+alt+f8'; '' for a key parse_hotkey rejects."""
    if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
        name = chr(vk).lower()
    elif 0x70 <= vk <= 0x87:
        name = f"f{vk - 0x70 + 1}"
    else:
        name = _KEY_NAMES.get(vk)
    if not name:
        return ""
    parts = [label for flag, label in (
        (MOD_CONTROL, "ctrl"), (MOD_ALT, "alt"), (MOD_SHIFT, "shift"), (MOD_WIN, "win"),
    ) if mods & flag]
    text = "+".join(parts + [name])
    try:
        parse_hotkey(text)
    except ValueError:
        return ""
    return text
