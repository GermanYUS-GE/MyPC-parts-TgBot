"""Совместимость деталей в сборке: сокет, тип памяти, слоты M.2."""
from collections import defaultdict

from bot.catalog import SINGLE_SLOTS
from bot.texts import esc, part_count


def build_warnings(parts):
    """Мягкие предупреждения о совместимости. Не запрещают, только подсказывают."""
    by = defaultdict(list)
    for p in parts:
        by[p["cat"]].append(p)
    warns = []
    mb = by["mb"][0] if by["mb"] else None
    cpu = by["cpu"][0] if by["cpu"] else None
    if mb and cpu:
        s_mb, s_cpu = mb["data"].get("socket"), cpu["data"].get("socket")
        if s_mb and s_cpu and s_mb != s_cpu:
            warns.append(f"Сокет процессора ({esc(s_cpu)}) не совпадает с платой ({esc(s_mb)})")
    if mb:
        mb_type = mb["data"].get("ram_type")
        slots = mb["data"].get("ram_slots")
        sticks = 0
        for r in by["ram"]:
            r_type = r["data"].get("ram_type")
            if mb_type and r_type and r_type != mb_type:
                text = f"Тип памяти {esc(r_type)} не совпадает с платой ({esc(mb_type)})"
                if text not in warns:
                    warns.append(text)
            sticks += r["data"].get("count") or 0
        if slots and sticks > slots:
            warns.append(f"Планок памяти {sticks}, а слотов на плате {slots}")
        m2, nvme = m2_slot_info(parts)
        if m2 is not None and nvme > m2:
            warns.append(f"NVMe-накопителей {nvme}, а слотов M.2 на плате {m2}")
    return warns


def ram_slot_info(parts):
    """(слотов на плате или None, занято планок)."""
    mb = next((p for p in parts if p["cat"] == "mb"), None)
    slots = mb["data"].get("ram_slots") if mb else None
    used = sum(int(p["data"].get("count") or 1) for p in parts if p["cat"] == "ram")
    return (int(slots) if isinstance(slots, (int, float)) else None), used


def is_nvme(part):
    return part["cat"] == "ssd" and str(part["data"].get("interface", "")).strip().lower() == "nvme"


def m2_slot_info(parts):
    """(слотов M.2 на плате или None, сколько NVMe уже стоит)."""
    mb = next((p for p in parts if p["cat"] == "mb"), None)
    slots = mb["data"].get("m2") if mb else None
    used = sum(part_count(p) for p in parts if is_nvme(p))
    return (int(slots) if isinstance(slots, (int, float)) else None), used


def _differ(a, b):
    """Оба значения указаны и не совпадают (без учёта регистра и пробелов)."""
    if a in (None, "") or b in (None, ""):
        return False
    return str(a).strip().lower() != str(b).strip().lower()


def incompatibility(part, parts):
    """Почему деталь не подходит к сборке (текст) или None, если подходит.
    Зависимости только у платы: с процессором (сокет), с памятью (тип DDR, число планок)
    и с NVMe-накопителями (слоты M.2). Всё остальное подходит к чему угодно."""
    d = part["data"]
    if part["cat"] == "mb":
        for p in parts:
            pd = p["data"]
            if p["cat"] == "cpu" and _differ(d.get("socket"), pd.get("socket")):
                return f"Сокет платы {d.get('socket')} не подходит к процессору {pd.get('socket')}"
            if p["cat"] == "ram" and _differ(d.get("ram_type"), pd.get("ram_type")):
                return f"Плата под {d.get('ram_type')}, а в сборке память {pd.get('ram_type')}"
        _, sticks = ram_slot_info(parts)
        slots = d.get("ram_slots")
        if isinstance(slots, (int, float)) and sticks > slots:
            return f"В сборке {sticks} планок памяти, а у платы слотов {int(slots)}"
        m2 = d.get("m2")
        _, nvme = m2_slot_info(parts)
        if isinstance(m2, (int, float)) and nvme > m2:
            return f"В сборке NVMe-накопителей {nvme}, а у платы слотов M.2 {int(m2)}"
        return None
    mb = next((p for p in parts if p["cat"] == "mb"), None)
    if mb is None:
        return None
    md = mb["data"]
    if part["cat"] == "cpu" and _differ(d.get("socket"), md.get("socket")):
        return f"Сокет процессора {d.get('socket')}, а у платы {md.get('socket')}"
    if part["cat"] == "ram" and _differ(d.get("ram_type"), md.get("ram_type")):
        return f"Память {d.get('ram_type')}, а плата под {md.get('ram_type')}"
    return None


def max_take(part, parts):
    """(сколько штук этой позиции можно положить в сборку, причина если 0)."""
    count = part_count(part)
    if part["cat"] in SINGLE_SLOTS:
        return 1, None
    if part["cat"] == "ram":
        slots, used = ram_slot_info(parts)
        if slots:
            if used >= slots:
                return 0, f"Свободных слотов памяти нет: занято {used} из {slots}"
            return min(count, slots - used), None
    if is_nvme(part):
        slots, used = m2_slot_info(parts)
        if slots is not None:
            if used >= slots:
                return 0, f"Свободных слотов M.2 нет: занято {used} из {slots}"
            return min(count, slots - used), None
    return count, None
