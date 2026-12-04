#!/usr/bin/env python3
"""
strap_editor.py
===============
Editor de consola para las straps (timings de memoria por rango de reloj) de
una vBIOS AMD AtomBIOS. Probado con R9 280X (Tahiti) y R9 290 (Hawaii).

Que hace
--------
1. Localiza las tablas reales de la vBIOS (nada de escanear bytes a lo bruto):
       ROM header -> Master Data Table -> VRAM_Info -> MemClkPatch
2. Lista las straps detectadas (reloj, bloque, offset, modulo de memoria).
3. Muestra el detalle de una strap:
       - los 12 registros MC del bloque (nombre + valor + offset en el ROM)
       - los campos de timing decodificados (tCL, tRFC, tRAS/tRC, tRP, ...)
4. Permite editar esos campos (o el dword completo de un registro).
5. Guarda una copia del ROM recalculando el checksum PCI.

Uso
---
    python strap_editor.py                 # busca .rom en la carpeta actual
    python strap_editor.py Tahiti.rom
    python strap_editor.py --help          # ayuda en ingles (por defecto)
    python strap_editor.py --es            # ayuda en espanol
    python strap_editor.py --help --es     # ayuda en espanol

Aviso
-----
Editar timings de VRAM puede impedir que la grafica arranque o corromper la
imagen de la vBIOS. Guarda SIEMPRE una copia y ten un metodo de recuperacion
(otra grafica / programador de BIOS). Usa bajo tu responsabilidad.
"""

from __future__ import annotations

import argparse
import glob
import os
import shutil
import struct
import sys
from pathlib import Path

from detect_straps import (
    extract_straps,
    find_rom_header,
    parse_master_data_table,
)

# ---------------------------------------------------------------------------
# Nombres de los registros MC (usRegIndex * 4 = direccion MMIO)
# ---------------------------------------------------------------------------
MC_REG_NAMES = {
    0x0A2F: "MC_SEQ_WR_CTL_D0",
    0x0A30: "MC_SEQ_WR_CTL_D1",
    0x0AD5: "MC_SEQ_WR_CTL_2",
    0x0A28: "MC_SEQ_RAS_TIMING",
    0x0A29: "MC_SEQ_CAS_TIMING",
    0x0A2A: "MC_SEQ_MISC_TIMING",
    0x0A2B: "MC_SEQ_MISC_TIMING2",
    0x0A2C: "MC_SEQ_PMG_TIMING",
    0x0A81: "MC_SEC_MISC1",
    0x0A8B: "MC_SEC_MISC3",
    0x0A5F: "MC_SEC_MISC8",
    0x09DD: "MC_ARB_DRAM_TIMING",
    0x09DE: "MC_ARB_DRAM_TIMING2",
}

# Campos editables: (nombre, shift, ancho, descripcion)
# Layout tomado de los registros GCN (mismo usado por AMDMemoryTweak).
MC_REG_FIELDS = {
    "MC_SEQ_WR_CTL_D0": [
        ("DAT_DLY", 0, 4, "latencia de datos"),
        ("DQS_DLY", 4, 4, "latencia DQS"),
        ("DQS_XTR", 8, 1, "preamble de escritura"),
        ("DAT_2Y_DLY", 9, 1, "retardo datos QDR"),
        ("ADR_2Y_DLY", 10, 1, "retardo direccion QDR"),
        ("CMD_2Y_DLY", 11, 1, "retardo comando QDR"),
        ("OEN_DLY", 12, 4, "latencia de habilitacion"),
        ("OEN_EXT", 16, 4, "output enable -> burst"),
        ("OEN_SEL", 20, 2, "seleccion de output enable"),
        ("ODT_DLY", 24, 4, "latencia on-die termination"),
        ("ODT_EXT", 28, 1, "ODT tras el burst"),
        ("ADR_DLY", 29, 1, "retardo de direccion"),
        ("CMD_DLY", 30, 1, "retardo de comando"),
    ],
    "MC_SEQ_RAS_TIMING": [
        ("tRCDW", 0, 5, "activo -> escritura"),
        ("tRCDWA", 5, 5, "activo -> escritura (auto-precharge)"),
        ("tRCDR", 10, 5, "activo -> lectura"),
        ("tRCDRA", 15, 5, "activo -> lectura (auto-precharge)"),
        ("tRRD", 20, 4, "activo banco A -> activo banco B"),
        ("tRC", 24, 7, "activo -> activo / refresh"),
    ],
    "MC_SEQ_CAS_TIMING": [
        ("NOPW", 0, 2, "ciclos extra entre escrituras"),
        ("NOPR", 2, 2, "ciclos extra entre lecturas"),
        ("tR2W", 4, 5, "lectura -> escritura"),
        ("tCCDL", 9, 3, "banco A -> banco B"),
        ("tR2R", 12, 4, "lectura -> lectura"),
        ("tW2R", 16, 5, "escritura -> lectura"),
        ("tCL", 24, 5, "latencia CAS"),
    ],
    "MC_SEQ_MISC_TIMING": [
        ("tRP_WRA", 0, 6, "escritura auto-precharge -> activo"),
        ("tRP_RDA", 8, 6, "lectura auto-precharge -> activo"),
        ("tRP", 15, 5, "periodo de precharge"),
        ("tRFC", 20, 9, "periodo de auto-refresh"),
    ],
    "MC_SEQ_MISC_TIMING2": [
        ("PA2RDATA", 0, 3, "retardo precharge -> lectura"),
        ("PA2WDATA", 4, 3, "retardo precharge -> escritura"),
        ("tFAW", 8, 5, "ventana de 4 activaciones"),
        ("REDC", 13, 3, "retardo extra de lectura"),
        ("WEDC", 16, 5, "retardo extra de escritura"),
        ("T32AW", 21, 4, "ventana t32aw"),
        ("WDATATR", 28, 4, "timing de escritura en training"),
    ],
    "MC_SEQ_PMG_TIMING": [
        ("CKSRE", 0, 3, "reloj tras CKSRE"),
        ("CKSRX", 4, 3, "reloj antes de CKSRX"),
        ("CKE_PULSE", 8, 4, "pulso minimo de CKE"),
        ("CKE", 12, 6, "tiempo de CKE"),
        ("SEQ_IDLE", 18, 3, "idle antes de liberar ready"),
        ("CKE_PULSE_MSB", 23, 1, "bit alto de CKE_PULSE"),
        ("SEQ_IDLE_SS", 24, 8, "idle en spread spectrum"),
    ],
    "MC_SEC_MISC1": [
        ("MR0_WL", 0, 3, "write latency (MR0)"),
        ("MR0_CL", 3, 4, "CAS latency codificada (real = +4)"),
        ("MR0_WR", 8, 4, "write recovery (MR0)"),
        ("MR1_DS", 16, 2, "driver strength (MR1)"),
        ("MR1_DT", 18, 2, "data termination (MR1)"),
        ("MR1_ADR", 20, 2, "termination de direccion (MR1)"),
        ("MR1_RDBI", 24, 1, "read DBI (MR1)"),
        ("MR1_WDBI", 25, 1, "write DBI (MR1)"),
    ],
    "MC_ARB_DRAM_TIMING": [
        ("ACTRD", 0, 8, "activo -> lectura (arbitro)"),
        ("ACTWR", 8, 8, "activo -> escritura (arbitro)"),
        ("RASMACTRD", 16, 8, "RAS -> activo / lectura"),
        ("RASMACTWR", 24, 8, "RAS -> activo / escritura"),
    ],
    "MC_ARB_DRAM_TIMING2": [
        ("RAS2RAS", 0, 8, "refresh a refresh"),
        ("RP", 8, 8, "precharge (arbitro)"),
        ("WRPLUSRP", 16, 8, "escritura + precharge"),
        ("BUS_TURN", 24, 8, "cambio de sentido del bus"),
    ],
}

# ---------------------------------------------------------------------------
# Utilidades de consola
# ---------------------------------------------------------------------------
def clear_screen() -> None:
    os.system("cls" if os.name == "nt" else "clear")


def pause(msg: str = "Pulsa Enter para continuar...") -> None:
    try:
        input(msg)
    except (EOFError, KeyboardInterrupt):
        pass


def ask(prompt: str) -> str | None:
    """Lee una linea. Devuelve None con Ctrl+C / EOF."""
    try:
        return input(prompt)
    except (EOFError, KeyboardInterrupt):
        print()
        return None


def banner(title: str) -> None:
    line = "=" * 78
    print(line)
    print(title)
    print(line)


# ---------------------------------------------------------------------------
# Carga y edicion
# ---------------------------------------------------------------------------
def load_rom(path: Path) -> tuple[bytearray, dict] | None:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        print(f"[ERROR] No se pudo leer {path}: {exc}")
        return None

    buf = bytearray(raw)
    try:
        rom_header = find_rom_header(buf)
        mdt, tables = parse_master_data_table(buf, rom_header)
        vram_off = tables.get("VRAM_Info")
        if vram_off is None:
            print("[ERROR] La Master Data Table no contiene VRAM_Info.")
            return None
        result = extract_straps(buf, vram_off)
    except (ValueError, struct.error) as exc:
        print(f"[ERROR] {exc}")
        return None

    result.update(
        {
            "file": path.name,
            "path": path,
            "rom_header": rom_header,
            "master_data_table": mdt,
            "data_tables": tables,
        }
    )
    if not result["straps"]:
        print("[ERROR] No se detectaron straps en esta vBIOS.")
        return None
    result["baseline"] = bytes(buf)
    return buf, result


def read_payload(buf: bytearray, strap: dict) -> bytes:
    start = strap["data_offset"]
    return bytes(buf[start : start + strap["payload_size"]])


def build_registers(buf: bytearray, block: dict, strap: dict) -> list[dict]:
    """Reparte los 48 bytes de la strap entre los registros de la tabla indice."""
    payload = read_payload(buf, strap)
    out: list[dict] = []
    pos = 0
    prev_value = None
    prev_offset = None

    for i, (reg, pre) in enumerate(block["registers"]):
        length = pre & 0x7F
        placeholder = bool(pre & 0x80)
        alias = length == 0

        if alias:
            value = prev_value
            file_offset = prev_offset
        else:
            file_offset = strap["data_offset"] + pos
            value = int.from_bytes(payload[pos : pos + length], "little")
            pos += length
            prev_value = value
            prev_offset = file_offset

        name = MC_REG_NAMES.get(reg, f"REG_{reg:04X}")
        fields = []
        if length == 4 and not alias:
            for fname, shift, width, desc in MC_REG_FIELDS.get(name, []):
                mask = (1 << width) - 1
                fields.append(
                    {
                        "name": fname,
                        "shift": shift,
                        "width": width,
                        "desc": desc,
                        "value": (value >> shift) & mask,
                        "max": mask,
                    }
                )

        out.append(
            {
                "index": i,
                "reg": reg,
                "mmio": reg * 4,
                "name": name,
                "value": value,
                "file_offset": file_offset,
                "length": length,
                "alias": alias,
                "placeholder": placeholder,
                "fields": fields,
            }
        )
    return out


def set_bits(value: int, shift: int, width: int, new_value: int) -> int:
    mask = ((1 << width) - 1) << shift
    return (value & ~mask) | ((new_value << shift) & mask)


def fix_checksum(buf: bytearray) -> tuple[bool, int]:
    """Recalcula el checksum PCI (byte 0x21) sobre el tamano declarado en 0x02."""
    if len(buf) < 0x22:
        return False, 0
    size = buf[2] * 512
    if size < 512 or size > len(buf):
        return False, 0
    total = sum(buf[:size]) & 0xFF
    buf[0x21] = (buf[0x21] - total) & 0xFF
    return True, size


# ---------------------------------------------------------------------------
# Vistas
# ---------------------------------------------------------------------------
def show_main(buf: bytearray, result: dict, dirty: bool) -> None:
    clear_screen()
    vram = result["vram_info"]
    straps = result["straps"]
    banner(" EDITOR DE STRAPS DE MEMORIA - AMD AtomBIOS ")
    print(f" Archivo : {result['file']}  ({len(buf)} bytes / 0x{len(buf):X})")
    print(
        f" VRAM    : {vram['num_modules']} modulo(s)  "
        f"{', '.join(m.get('part_number') or '?' for m in vram['modules'])}"
    )
    print(f" Straps  : {len(straps)}   {'[MODIFICADO]' if dirty else ''}")
    print()
    size = straps[0]["payload_size"]
    header = f" {'#':>2}  {'Reloj':>9}  Strap en hexadecimal ({size} bytes)"
    print(header)
    print("-" * len(header))
    for s in straps:
        payload = read_payload(buf, s)
        hex_text = " ".join(
            payload[i : i + 4].hex().upper() for i in range(0, len(payload), 4)
        )
        print(f" {s['index']:>2}  {s['clock_mhz']:>7.2f}  {hex_text}")
    print()
    print(" [n] Ver/editar strap n        [s] Guardar copia del ROM")
    print(" [o] Abrir otro ROM            [q] Salir")
    print()


# ---------------------------------------------------------------------------
# Entrada de teclado y pantalla completa (estilo BIOS)
# ---------------------------------------------------------------------------
USE_ANSI = False


def enable_ansi() -> bool:
    """Activa secuencias ANSI en la consola de Windows si es posible."""
    global USE_ANSI
    if os.name != "nt":
        USE_ANSI = True
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)
            USE_ANSI = True
            return True
    except Exception:
        pass
    USE_ANSI = False
    return False


def _key_windows() -> str | None:
    import msvcrt

    ch = msvcrt.getwch()
    if ch in ("\x00", "\xe0"):
        code = msvcrt.getwch()
        return {
            "H": "up",
            "P": "down",
            "K": "left",
            "M": "right",
            "I": "pgup",
            "Q": "pgdn",
            "G": "home",
            "O": "end",
        }.get(code)
    if ch == "\r":
        return "enter"
    if ch == "\x1b":
        return "esc"
    if ch == "\x08":
        return "backspace"
    if ch == "\x03":
        raise KeyboardInterrupt
    return ch


def _key_posix() -> str | None:
    import select
    import termios
    import tty

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        ch = sys.stdin.read(1)
        if ch == "\x1b":
            seq = ""
            while select.select([sys.stdin], [], [], 0.02)[0]:
                seq += sys.stdin.read(1)
                if seq in ("[A", "[B", "[C", "[D", "[H", "[F", "[5~", "[6~"):
                    break
            return {
                "[A": "up",
                "[B": "down",
                "[C": "right",
                "[D": "left",
                "[H": "home",
                "[F": "end",
                "[5~": "pgup",
                "[6~": "pgdn",
            }.get(seq)
        if ch in ("\r", "\n"):
            return "enter"
        if ch in ("\x7f", "\x08"):
            return "backspace"
        if ch == "\x03":
            raise KeyboardInterrupt
        return ch
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def get_key() -> str | None:
    return _key_windows() if os.name == "nt" else _key_posix()


def wait_key() -> None:
    try:
        get_key()
    except KeyboardInterrupt:
        pass


def draw_screen(lines: list[str]) -> None:
    text = "\n".join(lines)
    if USE_ANSI:
        sys.stdout.write("\x1b[H\x1b[J" + text)
    else:
        os.system("cls" if os.name == "nt" else "clear")
        sys.stdout.write(text)
    sys.stdout.flush()


# ---------------------------------------------------------------------------
# Editor navegable de campos de timing
# ---------------------------------------------------------------------------
def timing_rows(buf: bytearray, result: dict, strap: dict) -> list[dict]:
    """Empareja el valor actual (buffer) con el valor original (baseline)."""
    block = result["memclk_block"]
    now = build_registers(buf, block, strap)
    base = build_registers(result["baseline"], block, strap)
    rows: list[dict] = []
    for reg_now, reg_base in zip(now, base):
        for field_now, field_base in zip(reg_now["fields"], reg_base["fields"]):
            rows.append(
                {
                    "name": field_now["name"],
                    "desc": field_now["desc"],
                    "shift": field_now["shift"],
                    "width": field_now["width"],
                    "max": field_now["max"],
                    "value_now": field_now["value"],
                    "value_base": field_base["value"],
                    "reg_name": reg_now["name"],
                    "dword": reg_now["value"],
                    "file_offset": reg_now["file_offset"],
                }
            )
    return rows


def apply_field_value(buf: bytearray, row: dict, new_value: int) -> bool:
    if not (0 <= new_value <= row["max"]):
        return False
    dword = set_bits(row["dword"], row["shift"], row["width"], new_value)
    struct.pack_into("<I", buf, row["file_offset"], dword)
    return True


def draw_timing_editor(
    strap: dict,
    rows: list[dict],
    selected: int,
    start: int,
    view_h: int,
    editing: bool,
    draft: str,
    message: str,
) -> None:
    term = shutil.get_terminal_size((100, 32))
    width = max(64, term.columns - 1)
    end = min(len(rows), start + view_h)
    modified = any(r["value_now"] != r["value_base"] for r in rows)

    lines: list[str] = []
    lines.append("=" * width)
    mod_tag = "   [MODIFICADO]" if modified else ""
    lines.append(
        f" STRAP #{strap['index']}   {strap['clock_mhz']:.2f} MHz{mod_tag}"
    )
    lines.append("=" * width)
    lines.append(
        f"  {'Campo':<14} {'Valor actual':>12} {'Valor editable':>13}  Rango"
    )
    lines.append("-" * width)

    for i in range(start, end):
        row = rows[i]
        mark = "> " if i == selected else "  "
        if editing and i == selected:
            editable = (draft if draft else "") + "_"
        else:
            editable = str(row["value_now"])
        if row["value_now"] != row["value_base"]:
            editable += "*"
        text = (
            f"{mark}{row['name']:<14} {row['value_base']:>12} "
            f"{editable:>13}  {'0..' + str(row['max']):<7}"
        )
        if i == selected and USE_ANSI:
            text = "\x1b[7m" + text.ljust(width) + "\x1b[0m"
        lines.append(text)

    lines.append("-" * width)
    if message:
        lines.append(" " + message)
    else:
        desc = rows[selected]["desc"] if rows else ""
        lines.append(f"  {desc}")
    lines.append(
        f"  Campo {selected + 1}/{len(rows)}   "
        f"filas {start + 1}-{end} de {len(rows)}"
    )
    lines.append("")
    if editing:
        lines.append(
            "  Escribe el valor.  Enter = aplicar   Esc = cancelar   "
            "Backspace = borrar"
        )
    else:
        lines.append(
            "  Flechas arriba/abajo: mover   Izq/Der: -1/+1   "
            "Enter o 0-9: escribir valor"
        )
        lines.append(
            "  S: guardar ROM   X: ver bytes   R: editar dword   "
            "B o Esc: volver"
        )
    draw_screen(lines)


def timing_editor(buf: bytearray, result: dict, strap: dict) -> bool:
    """Bucle navegable. Devuelve True si se modifico algun valor."""
    selected = 0
    start = 0
    editing = False
    draft = ""
    message = ""
    dirty = False

    while True:
        rows = timing_rows(buf, result, strap)
        if not rows:
            return dirty
        selected = max(0, min(selected, len(rows) - 1))

        term = shutil.get_terminal_size((100, 32))
        view_h = max(6, term.lines - 9)
        if selected < start:
            start = selected
        if selected >= start + view_h:
            start = selected - view_h + 1
        start = max(0, min(start, max(0, len(rows) - view_h)))

        draw_timing_editor(
            strap, rows, selected, start, view_h, editing, draft, message
        )
        message = ""

        try:
            key = get_key()
        except KeyboardInterrupt:
            return dirty
        if key is None:
            continue

        row = rows[selected]

        if editing:
            if key == "esc":
                editing = False
                draft = ""
            elif key == "enter":
                if draft == "":
                    editing = False
                else:
                    value = int(draft)
                    if apply_field_value(buf, row, value):
                        dirty = True
                        editing = False
                        draft = ""
                    else:
                        message = (
                            f"[!] {row['name']} debe estar entre 0 y "
                            f"{row['max']}."
                        )
            elif key == "backspace":
                draft = draft[:-1]
            elif key.isdigit() and len(draft) < 6:
                draft += key
            continue

        if key == "up":
            selected -= 1
        elif key == "down":
            selected += 1
        elif key == "pgup":
            selected -= view_h
        elif key == "pgdn":
            selected += view_h
        elif key == "home":
            selected = 0
        elif key == "end":
            selected = len(rows) - 1
        elif key == "left":
            if apply_field_value(buf, row, row["value_now"] - 1):
                dirty = True
        elif key == "right":
            if apply_field_value(buf, row, row["value_now"] + 1):
                dirty = True
        elif key == "enter":
            editing = True
            draft = str(row["value_now"])
        elif key.isdigit():
            editing = True
            draft = key
        elif key in ("b", "B", "esc"):
            return dirty
        elif key in ("s", "S"):
            if save_rom(buf, result):
                result["baseline"] = bytes(buf)
                dirty = False
        elif key in ("x", "X"):
            show_bytes(buf, strap)
        elif key in ("r", "R"):
            regs = build_registers(buf, result["memclk_block"], strap)
            if edit_raw_register(buf, regs):
                dirty = True


def edit_raw_register(buf: bytearray, regs: list[dict]) -> bool:
    raw = ask(" Numero de registro a editar (Enter para cancelar): ")
    if raw is None:
        return False
    raw = raw.strip()
    if not raw:
        return False
    try:
        idx = int(raw, 0)
    except ValueError:
        print("[!] Numero no valido.")
        pause()
        return False
    match = next((r for r in regs if r["index"] == idx), None)
    if match is None or match["length"] != 4:
        print("[!] Ese registro no tiene un dword editable.")
        pause()
        return False

    print()
    print(f" {match['name']} = 0x{match['value']:08X}")
    raw = ask(" Nuevo dword en hex (Enter para cancelar): ")
    if raw is None:
        return False
    raw = raw.strip()
    if not raw:
        return False
    try:
        new_value = int(raw, 16)
    except ValueError:
        print("[!] Valor hex no valido.")
        pause()
        return False
    if not (0 <= new_value <= 0xFFFFFFFF):
        print("[!] Debe ser un dword de 32 bits.")
        pause()
        return False
    if new_value == match["value"]:
        print("[i] Sin cambios.")
        pause()
        return False

    struct.pack_into("<I", buf, match["file_offset"], new_value)
    print(
        f"[OK] {match['name']} 0x{match['value']:08X} -> 0x{new_value:08X}"
    )
    pause()
    return True


def show_bytes(buf: bytearray, strap: dict) -> None:
    data = read_payload(buf, strap)
    clear_screen()
    banner(f" BYTES DE LA STRAP #{strap['index']} ({strap['clock_mhz']:.2f} MHz) ")
    print(f" Offset de datos: 0x{strap['data_offset']:06X}  ({len(data)} bytes)")
    print()
    for row in range(0, len(data), 16):
        chunk = data[row : row + 16]
        hex_part = " ".join(f"{b:02X}" for b in chunk)
        ascii_part = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        print(f" {row:02X}  {hex_part:<47}  {ascii_part}")
    print()
    print(" Pulsa una tecla para volver...")
    wait_key()


def save_rom(buf: bytearray, result: dict) -> bool:
    src: Path = result["path"]
    clear_screen()
    banner(" GUARDAR COPIA DE LA VBIOS ")
    default = src.with_name(f"{src.stem}_mod{src.suffix}")
    print(f" Origen : {src}")
    print(f" Destino por defecto: {default.name}")
    print()
    print(" Se guardara una COPIA y se recalculara el checksum PCI.")
    print(" No se sobrescribe el archivo original salvo que lo pidas.")
    print()
    raw = ask(f" Ruta de salida [Enter = {default.name}]: ")
    if raw is None:
        return False
    raw = raw.strip()
    dest = Path(raw) if raw else default
    if not dest.is_absolute():
        dest = src.parent / dest

    if dest.resolve() == src.resolve():
        print()
        print("[!] El destino es el mismo archivo que el original.")
        confirm = ask(" Escribe SI para sobrescribirlo (se hara copia .bak): ")
        if (confirm or "").strip().upper() != "SI":
            print("[i] Cancelado.")
            pause()
            return False
        backup = src.with_name(src.name + ".bak")
        try:
            backup.write_bytes(src.read_bytes())
            print(f"[OK] Copia de seguridad: {backup.name}")
        except OSError as exc:
            print(f"[ERROR] No se pudo crear la copia de seguridad: {exc}")
            pause()
            return False
    elif dest.exists():
        confirm = ask(f" {dest.name} ya existe. Sobrescribir? (s/N): ")
        if (confirm or "").strip().lower() not in ("s", "si", "y", "yes"):
            print("[i] Cancelado.")
            pause()
            return False

    data = bytearray(buf)
    ok, size = fix_checksum(data)
    try:
        dest.write_bytes(data)
    except OSError as exc:
        print(f"[ERROR] No se pudo escribir {dest}: {exc}")
        pause()
        return False

    checksum = data[0x21] if len(data) > 0x21 else 0
    print()
    print(f"[OK] Guardado: {dest}")
    print(f"     Tamano: {len(data)} bytes")
    print(f"     Checksum PCI: 0x{checksum:02X} (cubre {size} bytes)")
    if not ok:
        print("     [AVISO] No se pudo recalcular el checksum (cabecera rara).")
    print()
    print(" Recuerda: flashear una vBIOS modificada puede dejar la grafica sin")
    print(" arrancar. Verifica el archivo antes de usarlo.")
    pause()
    return True


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def pick_rom(initial: str | None) -> Path | None:
    if initial:
        path = Path(initial)
        if path.is_file():
            return path
        print(f"[ERROR] No existe el archivo: {path}")
        return None

    roms = sorted(glob.glob("*.rom") + glob.glob("*.bin"))
    if len(roms) == 1:
        return Path(roms[0])

    clear_screen()
    banner(" SELECCIONA UNA VBIOS ")
    if roms:
        for i, name in enumerate(roms, 1):
            print(f"  {i}. {name}")
        print()
        raw = ask(" Numero de ROM o ruta: ")
    else:
        print(" No se encontraron .rom/.bin en la carpeta actual.")
        raw = ask(" Ruta al archivo .rom: ")
    if raw is None:
        return None
    raw = raw.strip()
    if not raw:
        return None
    if raw.isdigit() and roms and 1 <= int(raw) <= len(roms):
        return Path(roms[int(raw) - 1])
    path = Path(raw)
    return path if path.is_file() else None


HELP_TEXT_EN = """
MEMORY STRAP EDITOR - AMD AtomBIOS (Tahiti / R9 280X)
=====================================================

WHAT IT IS
  A console tool to read and modify the memory straps (VRAM timings)
  of an AMD VBIOS that uses AtomBIOS tables. It is aimed at the Radeon
  R9 280X (Tahiti GPU), but the parser is generic and can read other
  compatible AMD VBIOS files.

WHAT IT IS FOR
  - Automatically detects the memory straps inside the ROM.
  - Shows each strap with its clock and its 48 bytes in hexadecimal.
  - Lets you edit the timings (tCL, tRFC, tRC, tFAW, ...) in a
    navigable, BIOS-like panel.
  - Saves a copy of the ROM and recalculates the 8-bit PCI checksum.

USAGE
  StrapEditor [ROM]

  StrapEditor Tahiti.rom    Open that ROM directly.
  StrapEditor               Look for .rom/.bin files in the current
                            folder and let you choose one.
  StrapEditor --es          Show this help in Spanish.

  Inside the editor:
    Up/Down arrows          Move between fields.
    Left/Right arrows       Decrease/increase the value by 1.
    Enter or 0-9            Type a value.
    S                       Save the ROM.
    X                       Show the strap bytes.
    R                       Edit a full dword.
    B or Esc                Go back.

DISCLAIMER
  THIS TOOL MODIFIES THE FIRMWARE (VBIOS) OF YOUR GRAPHICS CARD.
  USE IT AT YOUR OWN RISK.

  An incorrect, corrupt or incompatible VBIOS can:
    - Prevent the system from booting or displaying an image.
    - Brick the graphics card.
    - Permanently damage the hardware.
    - Void the manufacturer's warranty.

  Before flashing a modified VBIOS, make sure you have:
    - A copy of the original ROM.
    - A recovery method (integrated graphics, a second GPU or a
      hardware BIOS programmer).

  This application only recalculates the 8-bit PCI checksum (offset
  0x21). It does NOT recalculate the 32-bit CRC or the UEFI integrity
  hash, so a modification may fail validation on some systems.

  The author is not responsible for any damage, data loss or issue
  caused by the use of this tool. If you do not understand what you
  are doing, do not use it.
"""

HELP_TEXT_ES = """
EDITOR DE STRAPS DE MEMORIA - AMD AtomBIOS (Tahiti / R9 280X)
================================================================

QUE ES
  Herramienta de consola para leer y modificar las straps de memoria
  (temporizaciones de la VRAM) de una vBIOS AMD con tablas AtomBIOS.
  Esta pensada para la Radeon R9 280X (GPU Tahiti), aunque el parser es
  generico y puede leer otras vBIOS AMD compatibles.

PARA QUE SIRVE
  - Detecta automaticamente las straps dentro del ROM.
  - Muestra cada strap con su reloj y sus 48 bytes en hexadecimal.
  - Permite editar los tiempos (tCL, tRFC, tRC, tFAW, ...) de forma
    navegable, como en una BIOS.
  - Guarda una copia del ROM recalculando el checksum PCI de 8 bits.

USO
  StrapEditor [ROM]

  StrapEditor Tahiti.rom    Abre directamente ese ROM.
  StrapEditor               Busca archivos .rom/.bin en la carpeta actual
                            y te deja elegir.
  StrapEditor --es          Muestra esta ayuda en espanol.

  Dentro del editor:
    Flechas arriba/abajo    Moverte por los campos.
    Izquierda/derecha       Bajar/subir el valor en 1.
    Enter o 0-9             Escribir un valor.
    S                       Guardar el ROM.
    X                       Ver los bytes de la strap.
    R                       Editar un dword completo.
    B o Esc                 Volver.

DESCARGO DE RESPONSABILIDAD
  ESTA HERRAMIENTA MODIFICA EL FIRMWARE (vBIOS) DE TU TARJETA GRAFICA.
  USALA BAJO TU PROPIO RIESGO.

  Una vBIOS incorrecta, corrupta o incompatible puede:
    - Impedir que el equipo arranque o que de imagen.
    - Dejar la tarjeta grafica inutilizable (brick).
    - Estropear el hardware de forma permanente.
    - Anular la garantia del fabricante.

  Antes de flashear una vBIOS modificada, asegurate de tener:
    - Una copia del ROM original.
    - Un metodo de recuperacion (grafica integrada, segunda GPU o
      programador de BIOS por hardware).

  La aplicacion solo recalcula el checksum PCI de 8 bits (offset 0x21).
  NO recalcula el CRC de 32 bits ni el hash de integridad UEFI, por lo
  que una modificacion podria no pasar la validacion en algunos equipos.

  El autor no se hace responsable de ningun dano, perdida de datos o
  problema derivado del uso de esta herramienta. Si no entiendes lo que
  haces, no la uses.
"""


def show_help(spanish: bool) -> None:
    text = HELP_TEXT_ES if spanish else HELP_TEXT_EN
    print(text.strip("\n"))


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    enable_ansi()

    parser = argparse.ArgumentParser(
        prog="StrapEditor",
        add_help=False,
        description="Memory strap editor for AMD AtomBIOS VBIOS.",
    )
    parser.add_argument(
        "-h", "-help", "--help",
        action="store_true",
        dest="show_help",
        help="Show this help and exit / Muestra esta ayuda y sale.",
    )
    parser.add_argument(
        "--es",
        action="store_true",
        dest="spanish",
        help="Show the help in Spanish / Muestra la ayuda en espanol.",
    )
    parser.add_argument("rom_path", nargs="?", help="Path to the VBIOS .rom file")
    args = parser.parse_args()

    if args.show_help or (args.spanish and not args.rom_path):
        show_help(args.spanish)
        return 0

    path = pick_rom(args.rom_path)
    if path is None:
        print("[ERROR] No se selecciono ninguna vBIOS.")
        return 1

    loaded = load_rom(path)
    if loaded is None:
        return 1
    buf, result = loaded

    dirty = False
    while True:
        show_main(buf, result, dirty)
        cmd = ask(" Opcion: ")
        if cmd is None:
            break
        cmd = cmd.strip().lower()

        if cmd in ("q", "salir"):
            break
        if cmd in ("s", "guardar"):
            if save_rom(buf, result):
                result["baseline"] = bytes(buf)
                dirty = False
            continue
        if cmd in ("o", "abrir"):
            new_path = pick_rom(None)
            if new_path is None:
                continue
            if dirty:
                confirm = ask(" Hay cambios sin guardar. Abrir igualmente? (s/N): ")
                if (confirm or "").strip().lower() not in ("s", "si", "y", "yes"):
                    continue
            loaded = load_rom(new_path)
            if loaded is not None:
                buf, result = loaded
                dirty = False
            continue
        try:
            idx = int(cmd, 0)
        except ValueError:
            continue
        match = next((s for s in result["straps"] if s["index"] == idx), None)
        if match is None:
            continue
        if timing_editor(buf, result, match):
            dirty = True

    if dirty:
        print()
        print(" Tienes cambios sin guardar. Saliendo sin escribir el ROM.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
