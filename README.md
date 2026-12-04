# tahiti-strap-moddin

## ⚠️ Disclaimer

**THIS TOOL MODIFIES THE FIRMWARE (VBIOS) OF YOUR GRAPHICS CARD. USE IT AT
YOUR OWN RISK.**

An incorrect, corrupt or incompatible VBIOS can:

- prevent the system from booting or displaying an image;
- brick the graphics card;
- permanently damage the hardware;
- void the manufacturer's warranty.

Before flashing a modified VBIOS, make sure you have:

- a copy of the original ROM;
- a recovery method (integrated graphics, a second GPU, or a hardware BIOS
  programmer).

The application only recalculates the 8-bit PCI checksum. It does **not**
recalculate the 32-bit CRC or the UEFI integrity hash, so a modification may
fail validation on some systems.

The author is **not responsible** for any damage, data loss or issue caused
by the use of this tool. If you do not understand what you are doing, do not
use it.

---

A small console editor to inspect and modify the **memory straps (VRAM
timings)** of AMD VBIOS files that use **AtomBIOS** tables. It was created
for the **Radeon R9 280X (Tahiti)**, but the parser is generic and has also
been tested with a Hawaii-based R9 290.

## What it is

`tahiti-strap-moddin` reads the real firmware tables of an AMD VBIOS instead
of scanning raw bytes. It walks:

```
ROM header -> Master Data Table -> VRAM_Info -> MemClkPatch
```

and presents every detected memory strap in a BIOS-like, keyboard-driven
console panel. You can change individual timing values (tCL, tRFC, tRC,
tFAW, ...) or edit a whole 32-bit register, then save a patched copy of the
ROM with a valid 8-bit PCI checksum.

## Features

- Parses genuine AtomBIOS structures (no guessing by offsets).
- Lists each strap with its clock and its 48-byte payload in hex.
- Decodes the 12 MC registers of a strap into named timing fields.
- BIOS-style navigable editor: `Campo / Valor actual / Valor editable / Rango`.
- Marks modified values with `*` and shows `[MODIFICADO]` in the header.
- Edits individual fields or raw dwords (`R`).
- Saves to a new file by default and recalculates the 8-bit PCI checksum.
- Bilingual help: **English by default**, **Spanish with `--es`**.
- Pure Python standard library: no third-party dependencies.

## Requirements

- Python **3.10+** (tested on 3.13.0).
- Windows console (`msvcrt`) or a POSIX terminal (`termios`).

## Usage

```bash
python src/strap_editor.py                  # find .rom/.bin in the current folder
python src/strap_editor.py Tahiti.rom       # open a ROM directly
python src/strap_editor.py -h               # help in English (default)
python src/strap_editor.py --es             # help in Spanish
python src/strap_editor.py --es Tahiti.rom  # open the app (only the help changes)
```

Inside the editor:

| Key | Action |
| --- | --- |
| Up / Down | Move between fields |
| Left / Right | Decrease / increase the value by 1 |
| Enter or `0-9` | Type a value |
| `S` | Save the ROM |
| `X` | Show the strap bytes |
| `R` | Edit a full dword |
| `B` / `Esc` | Go back |

## Project layout

```
src/
  strap_editor.py    # console editor (TUI)
  detect_straps.py   # AtomBIOS / strap parser
  test_bios/         # test ROMs (gitignored)
```

## How it works

1. `find_rom_header` locates the AtomBIOS ROM header.
2. `parse_master_data_table` finds the `VRAM_Info` table.
3. `extract_straps` reads the `MemClkPatch` init-register block.
4. Each strap is `usRegDataBlkSize` bytes: a 4-byte `ulMemoryID` (clock +
   block id) followed by a 48-byte payload.
5. The payload is split into 12 dwords mapped to 12 MC registers and
   decoded into named bitfields.
6. On save, the 8-bit PCI checksum at offset `0x21` is recalculated over
   `buf[2] * 512` bytes.

## Checksum note

Only the **8-bit PCI checksum at `0x21`** is recalculated. The **32-bit CRC**
(`BIOS_IDTF` / `usCRC_BlockOffset`) and the **16-byte UEFI integrity hash**
are left untouched. On legacy/CSM setups this is usually enough, but some
UEFI systems may reject a modified ROM.

---

# Español

## ⚠️ Descargo de responsabilidad

**ESTA HERRAMIENTA MODIFICA EL FIRMWARE (vBIOS) DE TU TARJETA GRÁFICA. ÚSALA
BAJO TU PROPIO RIESGO.**

Una vBIOS incorrecta, corrupta o incompatible puede:

- impedir que el equipo arranque o que dé imagen;
- dejar la tarjeta gráfica inutilizable (brick);
- estropear el hardware de forma permanente;
- anular la garantía del fabricante.

Antes de flashear una vBIOS modificada, asegúrate de tener:

- una copia del ROM original;
- un método de recuperación (gráfica integrada, segunda GPU o programador de
  BIOS por hardware).

La aplicación solo recalcula el checksum PCI de 8 bits. **No** recalcula el
CRC de 32 bits ni el hash de integridad UEFI, por lo que una modificación
podría no pasar la validación en algunos equipos.

El autor **no se hace responsable** de ningún daño, pérdida de datos o
problema derivado del uso de esta herramienta. Si no entiendes lo que haces,
no la uses.

---

Editor de consola para inspeccionar y modificar los **straps de memoria
(temporizaciones de la VRAM)** de vBIOS AMD con tablas **AtomBIOS**. Está
pensado para la **Radeon R9 280X (Tahiti)**, aunque el parser es genérico y
también se ha probado con una R9 290 (Hawaii).

## Qué es

`tahiti-strap-moddin` lee las tablas reales del firmware en lugar de escanear
bytes. Recorre:

```
cabecera del ROM -> Master Data Table -> VRAM_Info -> MemClkPatch
```

y muestra cada strap detectada en un panel de consola navegable, estilo BIOS.
Puedes cambiar valores de timing sueltos (tCL, tRFC, tRC, tFAW, ...) o editar
un registro de 32 bits completo, y luego guardar una copia del ROM con el
checksum PCI de 8 bits válido.

## Características

- Parsea estructuras AtomBIOS reales (sin adivinar offsets).
- Lista cada strap con su reloj y sus 48 bytes en hexadecimal.
- Decodifica los 12 registros MC de una strap en campos con nombre.
- Editor navegable estilo BIOS: `Campo / Valor actual / Valor editable / Rango`.
- Marca los valores modificados con `*` y muestra `[MODIFICADO]` en la cabecera.
- Edita campos sueltos o el dword completo (`R`).
- Guarda en un archivo nuevo por defecto y recalcula el checksum PCI de 8 bits.
- Ayuda bilingüe: **inglés por defecto**, **español con `--es`**.
- Solo biblioteca estándar de Python: sin dependencias externas.

## Requisitos

- Python **3.10+** (probado en 3.13.0).
- Consola de Windows (`msvcrt`) o terminal POSIX (`termios`).

## Uso

```bash
python src/strap_editor.py                  # busca .rom/.bin en la carpeta actual
python src/strap_editor.py Tahiti.rom       # abre un ROM directamente
python src/strap_editor.py -h               # ayuda en inglés (por defecto)
python src/strap_editor.py --es             # ayuda en español
python src/strap_editor.py --es Tahiti.rom  # abre la app (solo cambia la ayuda)
```

Dentro del editor:

| Tecla | Acción |
| --- | --- |
| Arriba / Abajo | Moverte entre campos |
| Izquierda / Derecha | Bajar / subir el valor en 1 |
| Enter o `0-9` | Escribir un valor |
| `S` | Guardar el ROM |
| `X` | Ver los bytes de la strap |
| `R` | Editar un dword completo |
| `B` / `Esc` | Volver |

## Estructura del proyecto

```
src/
  strap_editor.py    # editor de consola (TUI)
  detect_straps.py   # parser de AtomBIOS / straps
  test_bios/         # ROMs de prueba (ignorados por git)
```

## Cómo funciona

1. `find_rom_header` localiza la cabecera AtomBIOS del ROM.
2. `parse_master_data_table` encuentra la tabla `VRAM_Info`.
3. `extract_straps` lee el bloque `MemClkPatch`.
4. Cada strap ocupa `usRegDataBlkSize` bytes: un `ulMemoryID` de 4 bytes
   (reloj + id de bloque) seguido de 48 bytes de datos.
5. Los datos se dividen en 12 dwords asociados a 12 registros MC y se
   decodifican en campos con nombre.
6. Al guardar, se recalcula el checksum PCI de 8 bits en el offset `0x21`
   sobre `buf[2] * 512` bytes.

## Nota sobre el checksum

Solo se recalcula el **checksum PCI de 8 bits en `0x21`**. El **CRC de 32
bits** (`BIOS_IDTF` / `usCRC_BlockOffset`) y el **hash de integridad UEFI de
16 bytes** se dejan intactos. En equipos con CSM/legacy suele ser suficiente,
pero algunos sistemas UEFI pueden rechazar un ROM modificado.
