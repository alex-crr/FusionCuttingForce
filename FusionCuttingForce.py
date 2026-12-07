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

# Fusion loads an add-in as a package and does NOT add its folder to sys.path for
# absolute sibling imports, so the add-in silently fails to load (the two working
# add-ins dodge this with relative imports `from .x import`). We keep ABSOLUTE
# imports -- so cutting_force.py / report.py / tests stay runnable standalone --
# and put our own folder on sys.path here, before importing them.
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

# Radial (ae) / axial (ap) engagement ids per operation strategy.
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
PANEL_ID = "CAMInspectPanel"          # native Milling > Inspect panel (App Store
TAB_ID = "MillingTab"                 # rule: don't create your own panel)
WORKSPACE_ID = "CAMEnvironment"
LEGACY_PANEL_ID = "cuttingForcePanel"  # our old custom panel -- removed in stop()

_DEV_RELOAD = False  # True only while developing (reload pure modules on Stop->Run)

_handlers = []


# --- CAM reading ------------------------------------------------------------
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

    # stickout (cantilever) = protrusion below holder = assembly - holder gauge
    # length (equals tool_bodyLength). Always from the tool; never user-forced.
    asm = length(["tool_assemblyGaugeLength"])
    hold = length(["tool_holderGaugeLength"])
    stickout = (asm - hold) if (asm and hold and asm > hold) \
        else (length(["tool_bodyLength"]) or length(["tool_overallLength"]))

    ap_est = ap is None or ap <= 0
    if ap_est:
        ap = length(["tool_stepdown"])           # tool default as a stand-in
    ae_est = ae is None or strat == "contour2d"  # slot assumption / approx radial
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
    """Nested payload: materials list + every setup -> operations, for the palette.

    overrides: {op_token: {"ae": mm, "ap": mm}} -- user-edited engagement values
    that replace the read/estimated ones for that operation.
    active_only: when True, show only setups whose model bodies belong to the
    active component (the root component counts as "everything" -> no filter).
    """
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
        for op in ops:
            if not _is_milling(op):
                continue
            try:
                # CAM Operation.entityToken comes back empty, so key the override
                # by setup+op name (unique and stable across recomputes).
                token = s.name + "::" + op.name
                inp, ae_est, ap_est = _inputs_for(op, mat)
                ov = overrides.get(token)
                if ov:
                    if ov.get("ae") is not None:
                        inp.radial_depth_mm = float(ov["ae"]); ae_est = False
                    if ov.get("ap") is not None:
                        inp.axial_depth_mm = float(ov["ap"]); ap_est = False
                rows.append((op.name, inp, cf.estimate(inp), ae_est, ap_est, token))
            except Exception:
                continue
        if rows:
            payload["setups"].append(report.setup_payload(s.name, rows))
    return payload


# --- Palette + bridge -------------------------------------------------------
def _show_palette(ui):
    pal = ui.palettes.itemById(PALETTE_ID)
    if pal:                       # recreate so the webview reloads fresh
        pal.deleteMe()
    url = os.path.join(_ADDIN_DIR, "palette", "report.html").replace("\\", "/")
    pal = ui.palettes.add(PALETTE_ID, CMD_NAME, url, True, True, True, 1040, 580)
    pal.dockingState = adsk.core.PaletteDockingStates.PaletteDockStateRight
    handler = HTMLHandler()
    pal.incomingFromHTML.add(handler)
    _handlers.append(handler)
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


# --- Command handlers -------------------------------------------------------
class ExecuteHandler(adsk.core.CommandEventHandler):
    def notify(self, args):
        ui = adsk.core.Application.get().userInterface
        try:
            _show_palette(ui)
        except Exception:
            ui.messageBox("Failed:\n" + traceback.format_exc())


class CreatedHandler(adsk.core.CommandCreatedEventHandler):
    def notify(self, args):
        args.command.helpFile = os.path.join(_ADDIN_DIR, "help.html")
        h = ExecuteHandler()
        args.command.execute.add(h)
        _handlers.append(h)


# --- Add-in lifecycle -------------------------------------------------------
def _build_ui(ui):
    # Icon verified working in isolation (the earlier "hang" was MCP flakiness, not
    # the resourceFolder). Native path, like FusionScale -- not forward-slashed.
    cmd_def = ui.commandDefinitions.itemById(CMD_ID) or \
        ui.commandDefinitions.addButtonDefinition(
            CMD_ID, CMD_NAME, "Estimate cutting forces of milling operations",
            os.path.join(_ADDIN_DIR, "resources"))
    h = CreatedHandler()
    cmd_def.commandCreated.add(h)
    _handlers.append(h)

    ws = ui.workspaces.itemById(WORKSPACE_ID)
    tab = ws.toolbarTabs.itemById(TAB_ID)              # native Milling tab
    panel = tab.toolbarPanels.itemById(PANEL_ID)       # native Inspect panel
    if panel and not panel.controls.itemById(CMD_ID):
        panel.controls.addCommand(cmd_def)


def run(context):
    ui = None
    try:
        # Dev convenience: reload pure modules on Stop->Run so edits land without a
        # full restart. OFF for release -- run() should only wire command events so
        # startup stays well under the App Store's 0.005 s load budget.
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
    ui = None
    try:
        ui = adsk.core.Application.get().userInterface
        pal = ui.palettes.itemById(PALETTE_ID)
        if pal:
            pal.deleteMe()
        ws = ui.workspaces.itemById(WORKSPACE_ID)
        tab = ws.toolbarTabs.itemById(TAB_ID)
        if tab:
            panel = tab.toolbarPanels.itemById(PANEL_ID)   # native Inspect panel
            if panel:
                ctrl = panel.controls.itemById(CMD_ID)
                if ctrl:
                    ctrl.deleteMe()                        # our control only; panel is native
            legacy = tab.toolbarPanels.itemById(LEGACY_PANEL_ID)
            if legacy:                                     # remove our old custom panel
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
        del _handlers[:]
    except Exception:
        if ui:
            ui.messageBox("Cutting Force stop failed:\n" + traceback.format_exc())
