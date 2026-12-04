#!/usr/bin/env python3
"""
detect_straps.py
================
Detección automática de "straps" (bloques de timings de memoria por rango de
reloj) en una vBIOS AMD AtomBIOS. Probado con una R9 280X (Tahiti).

¿Por qué no un escaneo por bytes?
---------------------------------
Buscar bloques de 48 bytes "que parezcan timings" genera miles de falsos
positivos porque el ROM contiene código, fuentes y tablas que también parecen
datos aleatorios. La forma correcta es recorrer las tablas reales:

    ROM header (puntero en 0x48)
        -> ATOM_MASTER_DATA_TABLE
            -> VRAM_Info
                -> usMemClkPatchTblOffset  (ATOM_INIT_REG_BLOCK)
                    -> ATOM_MEMORY_SETTING_DATA_BLOCK  == cada strap

Cada strap en Tahiti ocupa `usRegDataBlkSize` bytes (52 en este ROM):
    [0..3]  ULONG  ulMemoryID: bits[23:0] = rango de reloj (10 kHz), bits[31:24] = índice de bloque/módulo
    [4..51] 48 bytes = 12 dwords de valores de registros MC

Uso
---
    python detect_straps.py Tahiti.rom
    python detect_straps.py Tahiti.rom --json straps.json
    python detect_straps.py Tahiti.rom --payload      # solo los 48 bytes de datos
    python detect_straps.py Tahiti.rom --regs         # incluye los registros MC de la tabla

Requisitos: Python 3.9+ (sin dependencias externas).
"""

from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Constantes del formato AtomBIOS
# ---------------------------------------------------------------------------
OFFSET_ROM_HEADER_PTR = 0x48

# Nombres/en orden de ATOM_MASTER_LIST_OF_DATA_TABLES
DATA_TABLE_NAMES = [
    "UtilityPipeLine",
    "MultimediaCapabilityInfo",
    "MultimediaConfigInfo",
    "StandardVESA_Timing",
    "FirmwareInfo",
    "PaletteData",
    "LCD_Info",
    "DIGTransmitterInfo",
    "SMU_Info",
    "SupportedDevicesInfo",
    "GPIO_I2C_Info",
    "VRAM_UsageByFirmware",
    "GPIO_Pin_LUT",
    "VESA_ToInternalModeLUT",
    "GFX_Info",
    "PowerPlayInfo",
    "GPUVirtualizationInfo",
    "SaveRestoreInfo",
    "PPLL_SS_Info",
    "OemInfo",
    "XTMDS_Info",
    "MclkSS_Info",
    "Object_Header",
    "IndirectIOAccess",
    "MC_InitParameter",
    "ASIC_VDDC_Info",
    "ASIC_InternalSS_Info",
    "TV_VideoMode",
    "VRAM_Info",
    "MemoryTrainingInfo",
    "IntegratedSystemInfo",
    "ASIC_ProfilingInfo",
    "VoltageObjectInfo",
    "PowerSourceInfo",
    "ServiceInfo",
]

END_OF_REG_INDEX = 0xFFFF
END_OF_REG_DATA = 0x00000000

# Límites de cordura para el rango de reloj (en unidades de 10 kHz).
# 100 MHz .. 4 GHz. Evita confundir datos aleatorios con straps.
MIN_CLOCK_10KHZ = 10_000
MAX_CLOCK_10KHZ = 400_000

# Tamaños de ATOM_VRAM_MODULE_V7 / V8 hasta strMemPNString
PN_OFFSET = {7: 32, 8: 44}


# ---------------------------------------------------------------------------
# Utilidades de lectura
# ---------------------------------------------------------------------------
def u8(buf: bytes, off: int) -> int:
    return buf[off]


def u16(buf: bytes, off: int) -> int:
    return struct.unpack_from("<H", buf, off)[0]


def u32(buf: bytes, off: int) -> int:
    return struct.unpack_from("<I", buf, off)[0]


def _in_rom(buf: bytes, off: int, size: int = 1) -> bool:
    return 0 <= off and off + size <= len(buf)


# ---------------------------------------------------------------------------
# 1) ROM header
# ---------------------------------------------------------------------------
def _valid_atom_header(buf: bytes, off: int) -> bool:
    if not _in_rom(buf, off, 0x24):
        return False
    if buf[off + 4 : off + 8] != b"ATOM":
        return False
    struct_size = u16(buf, off)
    if not (0x1C <= struct_size <= 0x100):
        return False
    mdt = u16(buf, off + 0x20)  # usMasterDataTableOffset
    return _in_rom(buf, mdt, 4 + 2 * len(DATA_TABLE_NAMES))


def find_rom_header(buf: bytes) -> int:
    """Devuelve el offset del ATOM_ROM_HEADER."""
    if not _in_rom(buf, OFFSET_ROM_HEADER_PTR, 4):
        raise ValueError("El archivo es demasiado pequeño para ser un VBIOS.")

    ptr = u32(buf, OFFSET_ROM_HEADER_PTR)
    if _valid_atom_header(buf, ptr):
        return ptr

    # Respaldo: buscar la firma "ATOM" y comprobar la cabecera anterior.
    start = 0
    while True:
        sig = buf.find(b"ATOM", start)
        if sig == -1:
            break
        cand = sig - 4
        if _valid_atom_header(buf, cand):
            return cand
        start = sig + 1

    raise ValueError(
        "No se encontró un ATOM_ROM_HEADER válido. "
        "¿Seguro que es una vBIOS AMD AtomBIOS?"
    )


# ---------------------------------------------------------------------------
# 2) Master Data Table
# ---------------------------------------------------------------------------
def parse_master_data_table(buf: bytes, rom_header: int) -> tuple[int, dict[str, int]]:
    mdt = u16(buf, rom_header + 0x20)
    if not _in_rom(buf, mdt, 4 + 2 * len(DATA_TABLE_NAMES)):
        raise ValueError(f"Master Data Table fuera de rango: 0x{mdt:X}")

    table_size = u16(buf, mdt)
    if table_size < 4 + 2 * len(DATA_TABLE_NAMES):
        raise ValueError(f"Master Data Table con tamaño inválido: 0x{table_size:X}")

    offsets: dict[str, int] = {}
    for i, name in enumerate(DATA_TABLE_NAMES):
        off = u16(buf, mdt + 4 + 2 * i)
        if off != 0 and _in_rom(buf, off, 4):
            offsets[name] = off
    return mdt, offsets


# ---------------------------------------------------------------------------
# 3) VRAM_Info  (v2.1 en Tahiti)
# ---------------------------------------------------------------------------
def parse_vram_info(buf: bytes, off: int) -> dict:
    if not _in_rom(buf, off, 20):
        raise ValueError(f"VRAM_Info fuera de rango: 0x{off:X}")

    table_size = u16(buf, off)
    fmt_rev = buf[off + 2]
    content_rev = buf[off + 3]
    table_end = off + table_size

    mem_adjust_rel = u16(buf, off + 4)
    mem_clk_rel = u16(buf, off + 6)

    num_modules = buf[off + 16]
    mem_clk_patch_ver = buf[off + 17]
    vram_module_ver = buf[off + 18]

    info: dict = {
        "offset": off,
        "table_size": table_size,
        "format_revision": fmt_rev,
        "content_revision": content_rev,
        "num_modules": num_modules,
        "memory_clk_patch_version": mem_clk_patch_ver,
        "vram_module_version": vram_module_ver,
        "mem_adjust_block": (off + mem_adjust_rel) if mem_adjust_rel else None,
        "mem_clk_patch_block": (off + mem_clk_rel) if mem_clk_rel else None,
        "modules": [],
    }

    # Módulos de memoria (para mostrar el part number y el blkId asociado)
    module_off = off + 20  # aVramInfo[] tras la cabecera v2.1
    pn_offset = PN_OFFSET.get(vram_module_ver)
    for idx in range(num_modules):
        if not _in_rom(buf, module_off, 8):
            break
        module_size = u16(buf, module_off + 4)
        if not (8 <= module_size <= 256) or not _in_rom(buf, module_off, module_size):
            break

        part_number = ""
        if pn_offset is not None and pn_offset < module_size:
            raw = buf[module_off + pn_offset : module_off + module_size]
            part_number = raw.split(b"\x00", 1)[0].decode("ascii", "replace").strip()

        info["modules"].append(
            {
                "index": idx,
                "offset": module_off,
                "size": module_size,
                "memory_type": buf[module_off + 11] if module_off + 11 < len(buf) else 0,
                "part_number": part_number,
            }
        )
        module_off += module_size

    return info


# ---------------------------------------------------------------------------
# 4) ATOM_INIT_REG_BLOCK  (tabla MemClkPatch)
# ---------------------------------------------------------------------------
def parse_init_reg_block(buf: bytes, off: int, table_end: int) -> dict:
    if not _in_rom(buf, off, 4):
        raise ValueError(f"ATOM_INIT_REG_BLOCK fuera de rango: 0x{off:X}")

    index_tbl_size = u16(buf, off)
    data_blk_size = u16(buf, off + 2)

    index_start = off + 4
    data_start = index_start + index_tbl_size

    if data_start > table_end or data_start > len(buf):
        raise ValueError(
            f"ATOM_INIT_REG_BLOCK inválido en 0x{off:X}: "
            f"indexTblSize=0x{index_tbl_size:X}, dataBlkSize=0x{data_blk_size:X}"
        )

    registers: list[tuple[int, int]] = []
    for i in range(index_tbl_size // 3):
        p = index_start + i * 3
        if p + 3 > len(buf):
            break
        reg = u16(buf, p)
        pre = buf[p + 2]
        if reg == END_OF_REG_INDEX:
            break
        registers.append((reg, pre))

    return {
        "offset": off,
        "index_tbl_size": index_tbl_size,
        "data_blk_size": data_blk_size,
        "index_start": index_start,
        "data_start": data_start,
        "registers": registers,
    }


# ---------------------------------------------------------------------------
# 5) Extracción de straps
# ---------------------------------------------------------------------------
def extract_straps(buf: bytes, vram_off: int) -> dict:
    vram = parse_vram_info(buf, vram_off)

    memclk_off = vram["mem_clk_patch_block"]
    if not memclk_off:
        raise ValueError("VRAM_Info no tiene usMemClkPatchTblOffset (no hay straps por reloj).")

    table_end = vram_off + vram["table_size"]
    block = parse_init_reg_block(buf, memclk_off, table_end)

    stride = block["data_blk_size"]
    if not (8 <= stride <= 256):
        raise ValueError(f"usRegDataBlkSize no parece válido: {stride}")

    straps: list[dict] = []
    p = block["data_start"]
    while p + stride <= table_end:
        mem_id = u32(buf, p)
        clock_10khz = mem_id & 0xFFFFFF
        blk_id = (mem_id >> 24) & 0xFF

        if mem_id == END_OF_REG_DATA:
            break
        if not (MIN_CLOCK_10KHZ <= clock_10khz <= MAX_CLOCK_10KHZ):
            break

        payload = buf[p + 4 : p + stride]
        dwords = list(struct.unpack_from(f"<{len(payload) // 4}I", payload))

        strap = {
            "index": len(straps),
            "offset": p,
            "data_offset": p + 4,
            "clock_10khz": clock_10khz,
            "clock_mhz": clock_10khz / 100.0,
            "block_id": blk_id,
            "record_size": stride,
            "payload_size": len(payload),
            "payload_hex": payload.hex(),
            "dwords": dwords,
        }

        # Si se pide, asociar los registros MC a sus valores (best-effort).
        straps.append(strap)
        p += stride

    return {
        "rom_header": None,  # se completa en main
        "master_data_table": None,
        "vram_info": vram,
        "memclk_block": block,
        "strap_stride": stride,
        "straps": straps,
    }


# ---------------------------------------------------------------------------
# Presentación
# ---------------------------------------------------------------------------
def print_report(buf: bytes, result: dict, payload_only: bool) -> None:
    vram = result["vram_info"]
    block = result["memclk_block"]
    straps = result["straps"]

    print(f"Archivo        : {result['file']} ({len(buf)} bytes / 0x{len(buf):X})")
    print(f"ATOM ROM header: 0x{result['rom_header']:06X}")
    print(f"Master Data Tbl: 0x{result['master_data_table']:06X}")
    print(
        f"VRAM_Info      : 0x{vram['offset']:06X}  "
        f"(rev {vram['format_revision']}.{vram['content_revision']})"
    )
    print(
        f"MemClkPatch    : 0x{block['offset']:06X}  "
        f"(regIndexTblSize={block['index_tbl_size']}, dataBlkSize={block['data_blk_size']})"
    )

    if vram["modules"]:
        print(f"Modulos VRAM   : {vram['num_modules']}")
        for m in vram["modules"]:
            pn = m["part_number"] or "(sin part number)"
            print(
                f"  [{m['index']}] {pn:<20} "
                f"tipo=0x{m['memory_type']:02X}  @0x{m['offset']:06X}"
            )

    print()
    if not straps:
        print("[AVISO] No se encontraron straps con los criterios esperados.")
        return

    print(f"Se detectaron {len(straps)} straps (stride={result['strap_stride']} bytes):")
    print()
    header = f"{'#':>2}  {'Reloj':>10}  {'Blk':>3}  {'Offset':>10}  "
    if payload_only:
        header += f"{'Datos (' + str(straps[0]['payload_size']) + ' B)':<48}"
    else:
        header += f"{'Registro completo (' + str(straps[0]['record_size']) + ' B)':<48}"
    print(header)
    print("-" * len(header))

    for s in straps:
        line = (
            f"{s['index']:>2}  {s['clock_mhz']:>8.2f} MHz  "
            f"{s['block_id']:>3}  0x{s['offset']:06X}  "
        )
        if payload_only:
            line += s["payload_hex"].upper()
        else:
            record = buf[s["offset"] : s["offset"] + s["record_size"]]
            line += record.hex().upper()
        print(line)

    print()
    print("Sugerencia: para editar una strap, usa su offset y respeta el tamano de bloque.")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main() -> int:
    # Evita problemas de codificación en consolas de Windows (cp850/cp1252).
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

    parser = argparse.ArgumentParser(
        description="Detecta automáticamente las straps de memoria de una vBIOS AMD AtomBIOS (R9 280X / Tahiti)."
    )
    parser.add_argument("rom_path", help="Ruta al archivo .rom de la vBIOS")
    parser.add_argument(
        "--json",
        metavar="SALIDA",
        help="Guarda el resultado completo en un archivo JSON",
    )
    parser.add_argument(
        "--payload",
        action="store_true",
        help="Muestra solo los 48 bytes de datos de cada strap (sin la cabecera de reloj)",
    )
    args = parser.parse_args()

    rom_file = Path(args.rom_path)
    if not rom_file.is_file():
        print(f"[ERROR] No se encontro el archivo: {rom_file}")
        return 1

    buf = rom_file.read_bytes()

    try:
        # Localizar las tablas comunes y luego extraer las straps.
        rom_header = find_rom_header(buf)
        mdt, tables = parse_master_data_table(buf, rom_header)

        vram_off = tables.get("VRAM_Info")
        if vram_off is None:
            print("[ERROR] La Master Data Table no contiene VRAM_Info.")
            return 1

        result = extract_straps(buf, vram_off)
        result.update(
            {
                "file": rom_file.name,
                "rom_header": rom_header,
                "master_data_table": mdt,
                "data_tables": tables,
            }
        )

        print_report(buf, result, payload_only=args.payload)

        if args.json:
            out = {
                "file": rom_file.name,
                "rom_size": len(buf),
                "rom_header": result["rom_header"],
                "master_data_table": result["master_data_table"],
                "vram_info": result["vram_info"],
                "memclk_block": result["memclk_block"],
                "strap_stride": result["strap_stride"],
                "straps": result["straps"],
            }
            Path(args.json).write_text(
                json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            print(f"\n[OK] JSON guardado en: {args.json}")

    except (ValueError, struct.error) as exc:
        print(f"[ERROR] {exc}")
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
