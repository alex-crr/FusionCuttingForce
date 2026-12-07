"""Cutting Force Estimator - Fusion 360 add-in entry point.

Adds a button to the Manufacture workspace that opens an interactive palette:
pick the material there and the report recomputes live. Operations are grouped
by Setup; the heaviest op per setup is starred for fixture sizing; ae/ap that
are not specified in the op (finish/cleanup over stock-to-leave) are flagged.

This is the ONLY Fusion-coupled module. Pure model = cutting_force.py,
payload shaping = report.py, drawing = palette/report.html.

Units: the Fusion API returns LENGTHS in centimetres; length params are *10 -> mm.
CAMParameters uses itemByName (not itemById). op.parameters holds everything.
"""
import importlib
import json
import os
import sys
import traceback

import adsk.core
import adsk.cam

_ADDIN_DIR = os.path.dirname(os.path.abspath(__file__))
if _ADDIN_DIR not in sys.path:
    sys.path.insert(0, _ADDIN_DIR)

import branch_info


class _Lazy:
    """Module imported on first attribute access, not at add-in load: the App
    Store requires run() < 5 ms and these imports (plus materials.json) cost more."""

    def __init__(self, name):
        self._name = name

    def __getattr__(self, attr):
        return getattr(importlib.import_module(self._name), attr)


cf = _Lazy("cutting_force")
materials = _Lazy("materials")
report = _Lazy("report")

PARAM_IDS = {
    "diameter": ["tool_diameter"],
    "flutes":   ["tool_numberOfFlutes"],
    "fz":       ["tool_feedPerTooth"],
    "rpm":      ["tool_spindleSpeed"],
}
CM_TO_MM = 10.0

ENGAGE = {
    "adaptive":          (["optimalLoad"], ["maximumStepdown"]),
    "adaptive2d":        (["optimalLoad"], ["maximumStepdown"]),
    "pocket2d":          (["stepover", "maximumStepover"], ["maximumStepdown"]),
    "face":              (["stepover"], ["maximumStepdown"]),
    "contour2d":         (["maximumStepover", "stepover"], ["maximumStepdown"]),
}
ENGAGE_DEFAULT = (["stepover", "optimalLoad", "maximumStepover", "tool_stepover"],
                  ["maximumStepdown", "stepdown", "tool_stepdown"])

CMD_ID = branch_info.scoped_id("cuttingForceEstimatorCmd", _ADDIN_DIR)
PALETTE_ID = branch_info.scoped_id("cuttingForcePalette", _ADDIN_DIR)
CMD_NAME = branch_info.label("Cutting Force", _ADDIN_DIR)
PANEL_ID = "CAMInspectPanel"
TAB_ID = "MillingTab"
WORKSPACE_ID = "CAMEnvironment"
LEGACY_PANEL_ID = "cuttingForcePanel"

_DEV_RELOAD = False

_created_handler = None
_exec_handler = None
_palette_handler = None


def _read(params, ids):
    """First id that resolves via itemByName (CAMParameters has no itemById)."""
    if params is None:
        return None
    for pid in ids:
        try:
            p = params.itemByName(pid)
            if p is not None:
                return p.value.value
        except Exception:
            continue
    return None


def _is_milling(op):
    v = _read(getattr(op, "parameters", None), ["tool_isMill"])
    return bool(v) if v is not None else True


def _inputs_for(op, mat):
    """Return (CutInputs, ae_estimated, ap_estimated). Lengths cm -> mm."""
    p = getattr(op, "parameters", None)

    def length(ids):
        v = _read(p, ids)
        return v * CM_TO_MM if v is not None else None

    strat = (getattr(op, "strategy", "") or "").lower()
    ae_ids, ap_ids = ENGAGE.get(strat, ENGAGE_DEFAULT)

    D = length(PARAM_IDS["diameter"])
    z = _read(p, PARAM_IDS["flutes"])
    fz = length(PARAM_IDS["fz"])
    ae = length(ae_ids)
    ap = length(ap_ids)
    rpm = _read(p, PARAM_IDS["rpm"])

    asm = length(["tool_assemblyGaugeLength"])
    hold = length(["tool_holderGaugeLength"])
    stickout = (asm - hold) if (asm and hold and asm > hold) \
        else (length(["tool_bodyLength"]) or length(["tool_overallLength"]))

    ap_est = ap is None or ap <= 0
    if ap_est:
        ap = length(["tool_stepdown"])
    ae_est = ae is None or strat == "contour2d"
    if ae is None:
        ae = D

    inp = cf.CutInputs(
        diameter_mm=D or 0.0,
        flutes=int(z) if z else 0,
        feed_per_tooth_mm=fz or 0.0,
        radial_depth_mm=ae or 0.0,
        axial_depth_mm=ap or 0.0,
        kc11=mat["kc11"], mc=mat["mc"],
        spindle_rpm=rpm,
        rake_min_deg=mat.get("rake_min"), rake_max_deg=mat.get("rake_max"),
        stickout_mm=stickout,
    )
    return inp, ae_est, ap_est


def _theme(app):
    try:
        if app.preferences.generalPreferences.userInterfaceTheme == \
                adsk.core.UserInterfaceThemes.DarkUITheme:
            return "dark"
    except Exception:
        pass
    return "light"


def _setup_component_names(s):
    """Names of the design components a setup machines (via its model bodies)."""
    names = set()
    try:
        for m in s.models:
            try:
                names.add(m.parentComponent.name)
            except Exception:
                pass
    except Exception:
        pass
    return names


def build_full_payload(app, mat_key, overrides=None, active_only=False):
    """Nested payload: materials list + every setup -> operations, for the palette."""
    overrides = overrides or {}
    active_name = root_name = None
    if active_only:
        design = app.activeDocument.products.itemByProductType("DesignProductType")
        try:
            active_name = design.activeComponent.name
            root_name = design.rootComponent.name
        except Exception:
            active_name = root_name = None
    filtering = bool(active_only and active_name and active_name != root_name)
    keys = list(materials.MATERIALS.keys())
    payload = {
        "materials": [[k, materials.MATERIALS[k]["name"]] for k in keys],
        "material_key": mat_key if mat_key in materials.MATERIALS else materials.DEFAULT_KEY,
        "theme": _theme(app),
        "branch": branch_info.dev_branch(_ADDIN_DIR),
        "active_only": active_only,
        "active_component": active_name if filtering else None,
        "setups": [],
    }
    cam = app.activeDocument.products.itemByProductType("CAMProductType")
    if cam is None:
        payload["error"] = "No CAM data. Switch to the Manufacture workspace first."
        return payload
    mat = materials.get(payload["material_key"])

    for s in cam.setups:
        if filtering and active_name not in _setup_component_names(s):
            continue
        try:
            ops = s.allOperations
        except Exception:
            ops = s.operations
        rows = []
        token_counts = {}
        for op in ops:
            if not _is_milling(op):
                continue
            op_name = getattr(op, "name", "Operation")
            base_token = f"{s.name}::{op_name}"
            count = token_counts.get(base_token, 0) + 1
            token_counts[base_token] = count
            token = base_token if count == 1 else f"{base_token}#{count}"
            try:
                inp, ae_est, ap_est = _inputs_for(op, mat)
                ov = overrides.get(token)
                if ov:
                    if ov.get("ae") is not None:
                        inp.radial_depth_mm = float(ov["ae"]); ae_est = False
                    if ov.get("ap") is not None:
                        inp.axial_depth_mm = float(ov["ap"]); ap_est = False
                rows.append((op_name, inp, cf.estimate(inp), ae_est, ap_est, token))
            except Exception as exc:
                inp = cf.CutInputs(0, 0, 0, 0, 0, mat["kc11"], mat["mc"])
                res = cf.CutResult(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
                                   warnings=[f"Failed to read operation: {exc}"])
                rows.append((op_name, inp, res, False, False, token))
        if rows:
            payload["setups"].append(report.setup_payload(s.name, rows))
    return payload


def _show_palette(ui):
    global _palette_handler
    pal = ui.palettes.itemById(PALETTE_ID)
    if pal:
        pal.deleteMe()
    url = os.path.join(_ADDIN_DIR, "palette", "report.html").replace("\\", "/")
    pal = ui.palettes.add(PALETTE_ID, CMD_NAME, url, True, True, True, 1040, 580)
    pal.dockingState = adsk.core.PaletteDockingStates.PaletteDockStateRight
    _palette_handler = HTMLHandler()
    pal.incomingFromHTML.add(_palette_handler)
    pal.isVisible = True


class HTMLHandler(adsk.core.HTMLEventHandler):
    def notify(self, args):
        app = adsk.core.Application.get()
        ui = app.userInterface
        try:
            a = adsk.core.HTMLEventArgs.cast(args)
            pal = ui.palettes.itemById(PALETTE_ID)
            if not pal or a.action not in ("ready", "recompute"):
                return
            if a.data:
                cfg = json.loads(a.data)
                mat_key = cfg.get("material") or materials.DEFAULT_KEY
                overrides = cfg.get("overrides") or {}
                active_only = bool(cfg.get("activeOnly", False))
            else:
                mat_key, overrides, active_only = materials.DEFAULT_KEY, {}, False
            payload = build_full_payload(app, mat_key, overrides, active_only)
            pal.sendInfoToHTML("render", json.dumps(payload))
        except Exception:
            ui.messageBox("Cutting Force error:\n" + traceback.format_exc())


class ExecuteHandler(adsk.core.CommandEventHandler):
    def notify(self, args):
        ui = adsk.core.Application.get().userInterface
        try:
            _show_palette(ui)
        except Exception:
            ui.messageBox("Failed:\n" + traceback.format_exc())


class CreatedHandler(adsk.core.CommandCreatedEventHandler):
    def notify(self, args):
        global _exec_handler
        args.command.helpFile = os.path.join(_ADDIN_DIR, "help.html")
        _exec_handler = ExecuteHandler()
        args.command.execute.add(_exec_handler)


def _build_ui(ui):
    global _created_handler
    cmd_def = ui.commandDefinitions.itemById(CMD_ID) or \
        ui.commandDefinitions.addButtonDefinition(
            CMD_ID, CMD_NAME, "Estimate cutting forces of milling operations",
            os.path.join(_ADDIN_DIR, "resources"))
    _created_handler = CreatedHandler()
    cmd_def.commandCreated.add(_created_handler)

    ws = ui.workspaces.itemById(WORKSPACE_ID)
    tab = ws.toolbarTabs.itemById(TAB_ID) if ws else None
    panel = tab.toolbarPanels.itemById(PANEL_ID) if tab else None
    if panel and not panel.controls.itemById(CMD_ID):
        panel.controls.addCommand(cmd_def)


def run(context):
    ui = None
    try:
        if _DEV_RELOAD:
            for m in ("materials", "cutting_force", "report"):
                try:
                    importlib.reload(importlib.import_module(m))
                except Exception:
                    pass
        ui = adsk.core.Application.get().userInterface
        _build_ui(ui)
    except Exception:
        if ui:
            ui.messageBox("Cutting Force start failed:\n" + traceback.format_exc())


def stop(context):
    global _created_handler, _exec_handler, _palette_handler
    ui = None
    try:
        ui = adsk.core.Application.get().userInterface
        pal = ui.palettes.itemById(PALETTE_ID)
        if pal:
            pal.deleteMe()
        ws = ui.workspaces.itemById(WORKSPACE_ID)
        tab = ws.toolbarTabs.itemById(TAB_ID) if ws else None
        if tab:
            panel = tab.toolbarPanels.itemById(PANEL_ID)
            if panel:
                ctrl = panel.controls.itemById(CMD_ID)
                if ctrl:
                    ctrl.deleteMe()
            legacy = tab.toolbarPanels.itemById(LEGACY_PANEL_ID)
            if legacy:
                lc = legacy.controls.itemById(CMD_ID)
                if lc:
                    lc.deleteMe()
                try:
                    legacy.deleteMe()
                except Exception:
                    pass
        cmd_def = ui.commandDefinitions.itemById(CMD_ID)
        if cmd_def:
            cmd_def.deleteMe()
        _created_handler = None
        _exec_handler = None
        _palette_handler = None
    except Exception:
        if ui:
            ui.messageBox("Cutting Force stop failed:\n" + traceback.format_exc())
