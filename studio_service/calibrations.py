"""Read the public accessibility labels of Studio's calibration dialog on demand."""
import json
import re

TITLE = "Flow Dynamics Calibration Result"
MAX_ROWS = 512
SAVED = "Flow Dynamics Calibration result has been saved to the printer"


def table(labels):
    """Use the exact columns of CaliHistoryDialog. Never guess from unrelated numbers.

    In wxGTK the K label is created before the optional nozzle labels. Other
    accessibility providers return the controls in layout order. Only accept
    a single consistent layout for the entire table.
    """
    if labels[-2:] == ["Filament", "Name"]:
        labels = labels[::-1]
    if labels[:2] != ["Name", "Filament"] or "Action" not in labels[:6]:
        return []
    last = labels.index("Action")
    extra = labels[2:last - 1]
    if labels[last - 1] != "Factor K" or extra not in ([], ["Nozzle ID"], ["Nozzle Flow"],
                                                      ["Nozzle ID", "Nozzle Flow"]):
        return []
    data = labels[last + 1:]
    width = 3 + len(extra)
    if not data or len(data) % width or len(data) > width * MAX_ROWS:
        return []
    rows = [data[i:i + width] for i in range(0, len(data), width)]
    layouts = []
    for k in sorted({2, width - 1}):
        parsed = []
        for fields in rows:
            if not re.fullmatch(r"[01][.,]\d{3}", fields[k]) or not fields[0]:
                break
            value = float(fields[k].replace(",", "."))
            columns = dict(zip(extra, fields[2:k] + fields[k + 1:]))
            position = columns.get("Nozzle ID", "")
            flow = columns.get("Nozzle Flow", "")
            if (value > 1 or (position and not re.fullmatch(r"R|N/A|\d{1,2}", position))
                    or (flow and not any(c.isalpha() for c in flow))):
                break
            parsed.append({"name": fields[0], "filament": fields[1], "value": value,
                           "position": position, "flow": flow})
        else:
            layouts.append(parsed)
    return layouts[0] if len(layouts) == 1 else []


def read_dialog(spi, window):
    pending = [window]
    toggles, diameters, tables = [], set(), []
    ready = empty = False
    count = 0
    while pending:
        parent = pending.pop()
        labels = []
        for node in parent:
            count += 1
            if count > 18000:
                return {"error": "format"}
            if not node:
                continue
            state = node.getState()
            if not state.contains(spi.STATE_VISIBLE):
                continue
            role = node.getRole()
            if role == spi.ROLE_LABEL:
                name = (node.name or "").strip()
                if len(name) > 256:
                    return {"error": "format"}
                labels.append(name)
                ready |= name == "Success to get history result"
                empty |= name == "No History Result"
            elif role == spi.ROLE_TOGGLE_BUTTON:
                toggles.append("right" if (state.contains(spi.STATE_CHECKED)
                                          or state.contains(spi.STATE_PRESSED)) else "left")
            # The only noneditable text field in this dialog is nozzle diameter.
            if role in (spi.ROLE_LABEL, spi.ROLE_COMBO_BOX, spi.ROLE_TEXT):
                text = (node.name or "").strip()
                if role == spi.ROLE_TEXT and not state.contains(spi.STATE_EDITABLE):
                    text = node.queryText().getText(0, 16).strip()
                diameter = re.fullmatch(r"(0[.,][2468])\s*mm", text)
                if diameter:
                    diameters.add(diameter.group(1).replace(",", "."))
            if node.childCount:
                pending.append(node)
        if "Factor K" in labels:
            tables.append(table(labels))
    if empty:
        return {"error": "empty"}
    if not ready:
        return {"error": "loading"}
    if len(tables) != 1 or not tables[0]:
        return {"error": "format"}
    return {"results": tables[0], "diameter": next(iter(diameters)) if len(diameters) == 1 else "",
            "side": toggles[0] if len(toggles) == 1 else ""}


def inspect_history(spi, window, side):
    result = read_dialog(spi, window)
    def visible(node):
        return node.getState().contains(spi.STATE_SHOWING)

    switches = spi.findAllDescendants(window, lambda n: n.getRole() == spi.ROLE_TOGGLE_BUTTON and visible(n))
    if len(switches) == 1:
        switch = switches[0]
        state = switch.getState()
        selected = "right" if (state.contains(spi.STATE_CHECKED) or state.contains(spi.STATE_PRESSED)) else "left"
        if side in ("left", "right") and side != selected:
            action = switch.queryAction()
            if state.contains(spi.STATE_ENABLED) and action.nActions == 1 and action.getName(0) == "click":
                # Only toggle the filter in the read-only view, never a calibration action.
                if action.doAction(0):
                    return {"error": "loading"}
            return {"error": "format"}
        result["side"] = selected
    else:
        result["side"] = "single" if not switches else ""
    label = spi.findDescendant(window, lambda n: n.getRole() == spi.ROLE_LABEL
                               and n.name == "Nozzle Diameter" and visible(n))
    if label:
        inputs = [n for n in label.parent if n.getRole() == spi.ROLE_PANEL and visible(n)]
        if len(inputs) == 1:
            box = inputs[0].queryComponent().getExtents(spi.DESKTOP_COORDS)
            result["diameter_box"] = [box.x, box.y, box.width, box.height]
    return result


def saved_notice(spi, window):
    """Match only the acknowledgement after Studio has saved Flow Dynamics."""
    return spi.findDescendant(window, lambda n: n.getRole() == spi.ROLE_LABEL
                              and " ".join((n.name or "").split()) == SAVED
                              and n.getState().contains(spi.STATE_SHOWING)) is not None


def read(side=""):
    import pyatspi as spi
    for app in spi.Registry.getDesktop(0):
        if not app or app.name != "bambu-studio":
            continue
        for window in app:
            if not window:
                continue
            if (side == "saved" and (window.name or "").endswith(" info")
                    and window.getState().contains(spi.STATE_SHOWING) and saved_notice(spi, window)):
                return {"saved": True}
            if (side != "saved" and window.name == TITLE and window.getRole() in (spi.ROLE_DIALOG, spi.ROLE_FRAME)
                    and window.getState().contains(spi.STATE_SHOWING)):
                return inspect_history(spi, window, side)
    return {"error": "dialog"}


if __name__ == "__main__":
    import sys
    print(json.dumps(read(sys.argv[1] if len(sys.argv) > 1 else ""), allow_nan=False))
