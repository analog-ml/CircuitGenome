"""The sized netlist: model cards, the DUT ``.subckt``, and the sizes written
into it.

Everything here is measurement-agnostic: emitting the technology's model
block, parsing the DUT ``.subckt`` and injecting sized W/L/R/Cc values.
:func:`sized_netlist` and :func:`pdk_netlist` return a sized design as SPICE
text; the testbenches wrap the same text in a rig
(:mod:`~circuitgenome.sizer.spice.rig`).
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from ..models import SizingResult, TechParams

#: The generic MOSFET model names a synthesized netlist uses: a body line whose
#: sixth token is one of these is a transistor the sizer sizes.
MOS_MODELS = ("nmos", "pmos")

#: The generic bipolar model name: a body line ``q… <c> <b> <e> pnp`` is a
#: technology's unit PNP, or several in parallel (``m=``).
BJT_MODEL = "pnp"


def has_bjt(body: list[str]) -> bool:
    """Whether a ``.subckt`` body has a bipolar transistor.

    :param body: the body lines (:func:`parse_subckt`).
    :returns: ``True`` when a line's model token is :data:`BJT_MODEL`.
    """
    return any(len(tok := line.split()) >= 5 and tok[4].lower() == BJT_MODEL
               for line in body)


def _bjt_section(tech: TechParams, corner: str | None) -> str:
    """The library section that holds a technology's bipolar models.

    :param tech: the technology.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :returns: the section's name.
    :raises ValueError: when the technology has no unit PNP: no ``pnp`` in
        its ``device_map``, or no bipolar section for the corner.
    """
    lib = tech.spice_lib
    section = lib.bjt_corners.get(corner or lib.corner) if lib else None
    if section is None or BJT_MODEL not in (tech.device_map or {}):
        raise ValueError(f"technology '{tech.name}' has no PNP: a circuit with a "
                         f"bipolar transistor cannot be simulated in it")
    return section


def _emit_model(tech: TechParams, corner: str | None = None,
                mismatch_seed: int | None = None, bjt: bool = False) -> str:
    """Return the SPICE ``.model``/``.include``/``.lib`` block for ``tech``.

    * ``spice_lib`` (foundry PDK, e.g. GF180MCU): ``.include`` the global design
      file (if any) then ``.lib "<file>" <corner>`` — devices are subcircuits.
      With ``mismatch_seed`` the library's ``mismatch_switch`` is turned on
      after the ``.lib`` and ngspice's random seed is fixed, so every device
      gets its own repeatable mismatch draw.  With ``bjt`` the corner's
      bipolar section is loaded after the corner's own.
    * ``spice_model`` (PTM): flat ``.include`` of ``.model nmos``/``pmos`` cards.
    * neither: synthesise a square-law ``.model`` from ``mu_cox``/``vth``/``lam``.

    :param tech: the technology whose models the block loads.
    :param corner: the PDK library corner; ``None`` uses the technology's
        nominal corner.
    :param mismatch_seed: turns on the PDK's device mismatch with this
        random seed; ``None`` leaves it off.
    :param bjt: load the bipolar models too: the circuit has a PNP.
    :returns: the block as deck text, each line ended by a newline.
    :raises ValueError: when ``mismatch_seed`` is given for a tech without a
        ``mismatch_switch`` — there is no mismatch model to turn on; or when
        ``bjt`` is asked of a technology without a unit PNP.
    """
    if mismatch_seed is not None and not (
            tech.spice_lib and tech.spice_lib.mismatch_switch):
        raise ValueError(f"{tech.name} has no mismatch model")
    bjt_section = _bjt_section(tech, corner) if bjt else None
    if tech.spice_lib:
        lib = tech.spice_lib
        out = f'.include "{lib.design}"\n' if lib.design else ""
        out += f'.lib "{lib.file}" {corner or lib.corner}\n'
        if bjt_section:
            out += f'.lib "{lib.file}" {bjt_section}\n'
        if mismatch_seed is not None:
            out += (f".param {lib.mismatch_switch}=1\n"
                    f".option seed={mismatch_seed}\n")
        return out
    if tech.spice_model:
        return f'.include "{tech.spice_model}"\n'
    n, p = tech.nmos, tech.pmos
    # Shichman-Hodges (level=1): KP=µCox, VTO=Vth, LAMBDA=λ.
    return (
        f".model nmos nmos level=1 kp={n.mu_cox:.6e} vto={n.vth:.4f} "
        f"lambda={n.lam:.4f} gamma=0 phi=0.7\n"
        f".model pmos pmos level=1 kp={p.mu_cox:.6e} vto={p.vth:.4f} "
        f"lambda={p.lam:.4f} gamma=0 phi=0.7\n"
    )


def _xref(ref: str) -> str:
    """Subcircuit instance name for a MOSFET ``ref`` (``m1_in`` → ``x1_in``).

    :param ref: the device's reference in the generic netlist.
    :returns: the instance name: a leading ``m`` replaced by ``x``, or ``x``
        put in front of any other ref.
    """
    return ("x" + ref[1:]) if ref[:1].lower() == "m" else ("x" + ref)


def dev_prefix(tech: TechParams, ref: str, model: str) -> str:
    """ngspice operating-point handle prefix for device ``ref`` inside ``Xdut``.

    PTM/generic instantiate ``.model`` MOSFETs (flat ``@m.xdut.<ref>``); a PDK
    with a ``device_map`` instantiates subcircuits, so the BSIM4 device sits one
    level deeper at the subckt's internal instance — ``m0`` by default (GF180),
    or ``tech.device_handle[model]`` when the PDK names it per cell (sky130's
    ``msky130_fd_pr__nfet_01v8``).

    :param tech: the technology the deck is built for.
    :param ref: the device's reference in the netlist, e.g. ``"m1_input_pair"``.
    :param model: the generic device type of ``ref`` (``"nmos"``/``"pmos"``).
    :returns: the prefix, e.g. ``"@m.xdut.x1_input_pair.m0"``; append
        ``[id]``, ``[vds]``, … to read one quantity.
    """
    if tech.device_map:
        handle = (tech.device_handle or {}).get(model, "m0")
        return f"@m.xdut.{_xref(ref)}.{handle}"
    return f"@m.xdut.{ref}"


def _emit_body(tech: TechParams, body: list[str]) -> list[str]:
    """Rewrite generic ``m… nmos/pmos`` lines as PDK subcircuit ``x…`` instances.

    No-op unless ``tech.device_map`` is set.  Maps the model token via the map
    (``nmos`` → ``nmos_3p3``) and lowercases ``W=``/``L=`` to the subckt params.
    For a ``wl_units="um"`` PDK (sky130) the SI micro suffix is dropped —
    ``w=10.0u`` → ``w=10.0`` — because the library's ``.option scale=1.0u``
    already interprets bare instance W/L as microns.  A generic ``q… pnp``
    line becomes an instance of the technology's unit PNP, its ``m=`` kept.

    :param tech: the technology the deck is built for.
    :param body: the ``.subckt`` body lines (:func:`parse_subckt`).
    :returns: the body lines, with each mapped device line rewritten and
        every other line kept as it is.
    """
    dm = tech.device_map
    if not dm:
        return body
    out: list[str] = []
    for line in body:
        tok = line.split()
        if len(tok) >= 5 and tok[4].lower() == BJT_MODEL and BJT_MODEL in dm:
            out.append(f"{_xref(tok[0])} {tok[1]} {tok[2]} {tok[3]} "
                       f"{dm[BJT_MODEL]} {' '.join(tok[5:])}".rstrip())
        elif len(tok) >= 6 and tok[5].lower() in dm:
            rest = " ".join(tok[6:]).replace("W=", "w=").replace("L=", "l=")
            if tech.wl_units == "um":
                rest = re.sub(r"\b([wl]=[0-9.]+)u\b", r"\1", rest)
            out.append(
                f"{_xref(tok[0])} {tok[1]} {tok[2]} {tok[3]} {tok[4]} "
                f"{dm[tok[5].lower()]} {rest}".rstrip())
        else:
            out.append(line)
    return out


def parse_subckt(netlist_text: str):
    """Split a netlist's single ``.subckt`` block into its parts.

    :param netlist_text: a SPICE netlist holding one ``.subckt`` … ``.ends``
        block.
    :returns: ``(name, ports, body_lines)``: the subcircuit's name, its ports
        in order, and its non-blank body lines.
    :raises StopIteration: when the text has no ``.subckt`` or no ``.ends``.
    """
    lines = netlist_text.splitlines()
    start = next(i for i, l in enumerate(lines) if l.strip().lower().startswith(".subckt"))
    end = next(i for i in range(start + 1, len(lines)) if lines[i].strip().lower().startswith(".ends"))
    head = lines[start].split()
    name, ports = head[1], head[2:]
    body = [l for l in lines[start + 1:end] if l.strip()]
    return name, ports, body


def sized_netlist(netlist_text: str, result: SizingResult) -> str:
    """Return ``netlist_text`` with the sized values from ``result`` injected.

    Each MOSFET in the single ``.subckt`` block gets its ``W=``/``L=``, sized
    load resistors get their ohm value and the compensation caps get their
    ``capacitors`` value — the same injection the verification decks use.  Any
    lines before the ``.subckt`` (title/comments) are preserved, so the output
    is a standalone flat netlist ready for SPICE.

    :param netlist_text: the unsized flat netlist, holding one ``.subckt``
        block.
    :param result: the sizing whose values are written in.
    :returns: the sized netlist text.
    :raises ValueError: when a MOSFET has no sizing entry — an exported design
        must be fully sized (an unsized device would silently run at the
        simulator's default W/L).
    """
    lines = netlist_text.splitlines()
    start = next(i for i, l in enumerate(lines) if l.strip().lower().startswith(".subckt"))
    name, ports, body = parse_subckt(netlist_text)
    unsized = unsized_mos_refs(body, result)
    if unsized:
        raise ValueError(
            f"netlist has unsized MOSFET(s): {', '.join(unsized)} — "
            "the sizing result carries no W/L for them")
    body = inject_sizes(body, result)
    out = lines[:start] + [f".subckt {name} {' '.join(ports)}"] + body + [".ends"]
    return "\n".join(out) + "\n"


def pdk_netlist(sized_text: str, tech: TechParams,
                base_dir: Path | str | None = None) -> str:
    """Rewrite a sized generic netlist into the PDK-native, simulatable form.

    The generic ``*_sized.ckt`` stays the canonical interchange format (the
    recognizer parses only generic ``nmos``/``pmos`` M-lines); this sibling is
    for running directly against the PDK: the corner ``.lib`` header plus the
    same rewrite the verification decks use (``m…`` → ``x…``, ``device_map``
    subcircuit names, native W/L units via ``wl_units``).  Header paths are
    emitted relative to ``base_dir`` (the export directory) when given,
    absolute otherwise — either way they are resolved on the machine that
    exported the file.  They are absolute too when ``base_dir`` is on another
    Windows drive than the library: no relative path leads from one drive to
    another.

    :param sized_text: the sized generic netlist (:func:`sized_netlist`).
    :param tech: the technology it was sized in.
    :param base_dir: the folder the file will be written to; ``None`` for
        absolute paths.
    :returns: the PDK-native netlist.
    :raises ValueError: for a tech without ``spice_lib`` + ``device_map`` —
        there is no PDK form to export; or for a netlist with a bipolar
        transistor in a technology without a unit PNP.
    """
    if not (tech.spice_lib and tech.device_map):
        raise ValueError(
            "pdk_netlist requires a PDK tech (spice_lib + device_map)")
    lib = tech.spice_lib

    def _path(p: str) -> str:
        """``p`` as the header names it, seen from ``base_dir``.

        :param p: a library file's absolute path.
        :returns: the path relative to ``base_dir``; ``p`` unchanged when
            ``base_dir`` is ``None`` or on another Windows drive.
        """
        if base_dir is None:
            return p
        try:
            return os.path.relpath(p, base_dir)
        except ValueError:      # base_dir is on another Windows drive
            return p

    name, ports, body = parse_subckt(sized_text)
    out = [f"* {name} sized for {tech.name} — PDK-native export "
           f"(corner: {lib.corner})",
           "* .lib/.include paths were resolved when this file was exported."]
    if lib.design:
        out.append(f'.include "{_path(lib.design)}"')
    out.append(f'.lib "{_path(lib.file)}" {lib.corner}')
    if has_bjt(body):
        out.append(f'.lib "{_path(lib.file)}" {_bjt_section(tech, None)}')
    out.append(f".subckt {name} {' '.join(ports)}")
    out += _emit_body(tech, body)
    out.append(".ends")
    return "\n".join(out) + "\n"


def unsized_mos_refs(body: list[str], result: SizingResult) -> list[str]:
    """MOSFET refs in ``body`` that :func:`inject_sizes` would leave unsized.

    :param body: the ``.subckt`` body lines (:func:`parse_subckt`).
    :param result: the sizing to look the refs up in.
    :returns: the refs of the MOSFET lines ``result.transistors`` has no
        entry for, in body order.
    """
    return [tok[0] for line in body
            if len(tok := line.split()) >= 6 and tok[5].lower() in MOS_MODELS
            and tok[0] not in result.transistors]


def inject_sizes(body: list[str], result: SizingResult) -> list[str]:
    """Set sized W/L (MOSFETs), C (comp caps), R (sized load resistors) and
    the count of unit devices a bipolar transistor stands for (``m=``).

    A MOSFET sized as ``fingers`` parallel devices is emitted as that many
    lines, ``<ref>`` then ``<ref>__f2`` …, each ``w_um / fingers`` wide.
    Lines the result does not size are kept as they are.

    :param body: the ``.subckt`` body lines (:func:`parse_subckt`).
    :param result: the sizing whose values are written in.
    :returns: the body lines with the sizes written in.
    """
    out = []
    for line in body:
        tok = line.split()
        ref = tok[0]
        if len(tok) >= 6 and tok[5].lower() in MOS_MODELS and ref in result.transistors:
            # A device wider than one PDK device is built from parallel
            # fingers; the first keeps the ref so op-point probes still find it.
            s = result.transistors[ref]
            for k in range(1, s.fingers + 1):
                name = ref if k == 1 else f"{ref}__f{k}"
                out.append(f"{name} {' '.join(tok[1:]).rstrip()} "
                           f"W={s.w_um / s.fingers:.5f}u L={s.l_um:.5f}u")
        elif (len(tok) >= 5 and tok[4].lower() == BJT_MODEL
              and ref in result.bjt_counts):
            out.append(f"{' '.join(tok[:5])} m={result.bjt_counts[ref]}")
        elif ref in result.resistors and len(tok) >= 4:
            # sized load resistor: replace the placeholder value with R (ohms)
            out.append(f"{tok[0]} {tok[1]} {tok[2]} {result.resistors[ref]:.4f}")
        elif ref in result.capacitors and len(tok) >= 4:
            # sized comp cap: replace the placeholder value with C (in pF)
            out.append(f"{tok[0]} {tok[1]} {tok[2]} {result.capacitors[ref] * 1e12:.4f}p")
        else:
            out.append(line.rstrip())
    return out


def dut(tech: TechParams, name: str, body: list[str],
        corner: str | None = None, mismatch_seed: int | None = None) -> str:
    """Title line + model block + the sized ``.subckt`` definition.

    The leading comment is mandatory: SPICE always treats the first deck line as
    the title and ignores it, which would otherwise swallow the first ``.model``.
    For a PDK tech the device lines are rewritten to subcircuit instances.
    The bipolar models are loaded only when the body has a bipolar transistor
    (:func:`has_bjt`), so a deck without one is unchanged by them.

    :param tech: the technology whose models the block includes.
    :param name: the subcircuit's name.
    :param body: the sized body lines (:func:`inject_sizes`).
    :param corner: the PDK library corner; ``None`` uses the technology's
        nominal corner.
    :param mismatch_seed: turns on the PDK's device mismatch with this seed
        (see :func:`_emit_model`); ``None`` leaves it off.
    :returns: the device-under-test block, with ``__PORTS__`` where a testbench
        writes the subcircuit's port list.
    :raises ValueError: when the body has a bipolar transistor and the
        technology has no unit PNP.
    """
    return ("* circuitgenome spice verification\n"
            + _emit_model(tech, corner, mismatch_seed, bjt=has_bjt(body))
            + f".subckt {name} __PORTS__\n"
            + "\n".join(_emit_body(tech, body)) + "\n.ends\n")
