"""Print-ready assembly instructions, drawn from the actual output solids."""

from pathlib import Path

import numpy as np
from PIL import Image
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from slice_connectors import placed
from slice_planes import Incline, frame
from slice_planes import basis as face_basis

NAVY = "#17283c"
SLATE = "#455974"
LIGHT = "#e1e7ed"
BLUE = "#196580"
ORANGE = "#b64418"
W, H = A4
PAD = 35
WIDTH = W - 2 * PAD


def illustration_mesh(solid, origin):
    """Retain the assembled coordinates. Print geometry is never simplified."""
    if solid.num_tri() > 6000:
        local = np.array(solid.bounding_box()).reshape(2, 3)
        solid = solid.simplify(float(np.ptp(local, axis=0).max()) / 550)
    mesh = solid.to_mesh()
    return (mesh.vert_properties[:, :3] - origin).astype("f"), mesh.tri_verts


def _draw_faces(xyz, faces, color, index, image, depth, ids):
    """Orthographic z-buffer. Process bounded batches of projected triangles."""
    tri = xyz[faces]
    a, b, c = tri.transpose(1, 0, 2)
    normals = np.cross(b - a, c - a)
    # The downward image Y axis reverses front-face winding.
    keep = normals[:, 2] < -1e-6
    tri = tri[keep]
    if not len(tri):
        return
    normals = normals[keep]
    normals /= np.linalg.norm(normals, axis=1, keepdims=True)
    light = np.clip(0.74 + normals @ np.array([0.24, 0.39, -0.27], dtype="f"), 0.48, 1.33)
    rgb = np.clip(light[:, None] * np.asarray(color) + np.maximum(light[:, None] - 1, 0) * 55, 0, 255).astype(
        "u1"
    )
    limits = np.array([image.shape[1], image.shape[0]]) - 1
    lo = np.clip(np.ceil(tri[:, :, :2].min(axis=1)).astype(int), 0, limits)
    hi = np.clip(np.floor(tri[:, :, :2].max(axis=1)).astype(int), 0, limits)
    extent = hi - lo + 1
    counts = extent[:, 0] * extent[:, 1]
    ends = np.cumsum(counts)
    begin = 0
    while begin < len(tri):
        end = int(ends.searchsorted(ends[begin] + 95000, side="right"))
        face = np.repeat(np.arange(begin, end), counts[begin:end])
        first = ends[begin - 1] if begin else 0
        begin = end
        if not len(face):
            continue
        pos = np.arange(len(face)) + first + counts[face] - ends[face]
        x = lo[face, 0] + pos % extent[face, 0]
        y = lo[face, 1] + pos // extent[face, 0]
        p, q, r = tri[face].transpose(1, 0, 2)
        dx, dy = x.astype("f") - p[:, 0], y.astype("f") - p[:, 1]
        q, r = q - p, r - p
        det = q[:, 0] * r[:, 1] - q[:, 1] * r[:, 0]
        u = (dx * r[:, 1] - dy * r[:, 0]) / det
        v = (dy * q[:, 0] - dx * q[:, 1]) / det
        mask = (u >= -1e-5) & (v >= -1e-5) & (u + v <= 1.00001)
        z = (p[:, 2] + u * q[:, 2] + v * r[:, 2])[mask]
        x, y, face = x[mask], y[mask], face[mask]
        np.maximum.at(depth, (y, x), z)
        visible = z == depth[y, x]
        image[y[visible], x[visible]] = rgb[face[visible]]
        ids[y[visible], x[visible]] = index


def exploded(plan, step, meshes, width=920):
    """Project the insertion normal to the right so B slides left into A."""
    axes = Incline(tuple(step["normal"])) if "normal" in step else frame(step["axis"])
    transform = face_basis(axes)
    direction = transform[:, 2]
    eye = transform @ [-0.79, 0.3, 0.55]
    eye /= np.linalg.norm(eye)
    right = direction - direction.dot(eye) * eye
    right /= np.linalg.norm(right)
    down = np.cross(right, eye)
    basis = np.array([right, down, eye], dtype="f").T
    groups = []
    for side, rgb in (("a", (83, 148, 181)), ("b", (235, 128, 69))):
        first, last = step[side]
        group = []
        for i in range(first, last + 1):
            vertices, faces = meshes[i - 1]
            group.append((vertices @ basis, faces, rgb, i))
        if side == "a":
            for pair in step["matches"]:
                for joint_id in plan["assembly"]["pairs"][pair]["joints"]:
                    joint = plan["joints"][joint_id]
                    if joint["loose"]:
                        dowel = placed(
                            axes,
                            joint["xyz"],
                            "round",
                            joint["diameter"] / 2,
                            -joint["depth"],
                            joint["depth"],
                        )
                        vertices, faces = illustration_mesh(dowel, np.zeros(3))
                        group.append((vertices @ basis, faces, (244, 184, 55), 250))
        groups.append(group)
    height = round(width * 0.29)
    bounds = [
        (
            np.min([xyz.min(axis=0) for xyz, *_ in group], axis=0),
            np.max([xyz.max(axis=0) for xyz, *_ in group], axis=0),
        )
        for group in groups
    ]
    top = min(low[1] for low, high in bounds)
    bottom = max(high[1] for low, high in bounds)
    scale = min((height - 8) / (bottom - top), (width * 0.86) / sum(high[0] - low[0] for low, high in bounds))
    mid = int(
        width * 0.5 + scale * ((bounds[0][1][0] - bounds[0][0][0]) - (bounds[1][1][0] - bounds[1][0][0])) / 2
    )
    image = np.full((height, width, 3), 255, dtype="u1")
    depth = np.full((height, width), -np.inf, dtype="f")
    ids = np.zeros((height, width), dtype="u1")
    for idx, group in enumerate(groups):
        x = mid + (1 if idx else -1) * width * 0.055 - scale * bounds[idx][1 - idx][0]
        for xyz, faces, color, ident in group:
            projected = xyz * scale + np.array([x, height / 2 - scale * (top + bottom) / 2, 0], dtype="f")
            _draw_faces(projected, faces, color, ident, image, depth, ids)
    seam = (ids != np.roll(ids, 1, axis=0)) | (ids != np.roll(ids, 1, axis=1))
    image[seam] = (image[seam] * 0.55).astype("u1")
    return Image.fromarray(image), mid / width


def _part(numbers):
    lo, hi = numbers
    return f"Del {lo:03}" if lo == hi else f"Del {lo:03}-{hi:03}"


def _qty(n, singular, plural):
    return f"{n} {singular if n == 1 else plural}"


def _size(n):
    return f"{n:g}".replace(".", ",")


def write_guide(path, name, plan, meshes, active_plate=1, other_plates=0, *, report=None):
    """Keep the engraved identifiers and the step drawings in lockstep."""
    doc = Canvas(str(path), pagesize=A4, pageCompression=1)
    doc.setTitle("Samlevejledning - " + name)
    doc.setAuthor("Fjord3D")
    guide = plan["assembly"]
    pairs, steps = guide["pairs"], guide["steps"]
    page = 0

    def text(x, top, value, size=10, color=NAVY, bold=False, align="left"):
        doc.setFillColor(HexColor(color))
        doc.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        draw = {"left": doc.drawString, "center": doc.drawCentredString, "right": doc.drawRightString}[align]
        draw(x, H - top, value)

    def rule(y, x=PAD, length=WIDTH, color=LIGHT, weight=0.7):
        doc.setStrokeColor(HexColor(color))
        doc.setLineWidth(weight)
        doc.line(x, H - y, x + length, H - y)

    def box(x, y, w, h, color, radius=4):
        doc.setFillColor(HexColor(color))
        doc.roundRect(x, H - y - h, w, h, radius, stroke=0, fill=1)

    def new_page():
        nonlocal page
        if page:
            doc.showPage()
        page += 1
        text(PAD, 33, "Fjord3D", 14, ORANGE, True)
        text(PAD + 70, 32, "SAMLEVEJLEDNING", 9, SLATE, True)
        title = Path(name).stem
        if doc.stringWidth(title, "Helvetica", 9) > 296:
            while doc.stringWidth(title, "Helvetica", 9) > 284:
                title = title[:-1]
            title += "..."
        text(W - PAD, 32, title, 9, SLATE, align="right")
        rule(44)
        rule(H - 39)
        text(PAD, H - 22, "Hold den blå del fast. Skub den orange del på i pilens retning.", 9, SLATE)
        text(W - PAD, H - 22, f"Side {page}", 9, SLATE, True, "right")
        return 58

    def plate(index):
        p = plan["layout"][index][0]
        return active_plate if p == 0 else other_plates + p + 1

    def heading(step_number, step, y, more=False):
        text(PAD, y + 14, f"Trin {step_number}" + (" (fortsat)" if more else ""), 15, NAVY, True)
        direction = step.get("direction", "-" + "XYZ"[step["axis"]])
        text(W - PAD, y + 13, "Skub i retning " + direction, 10, SLATE, True, "right")
        if more:
            return y + 23
        bookmark = f"step-{step_number}"
        doc.bookmarkPage(bookmark, fit="FitH", top=H - y + 12)
        doc.addOutlineEntry(f"Trin {step_number}   /   {_part(step['a'])} + {_part(step['b'])}", bookmark)
        figure, center = exploded(plan, step, meshes, width=880 if len(steps) <= 64 else 680)
        width = 368
        height = width * figure.height / figure.width
        x = (W - width) / 2
        y += 22
        doc.drawImage(ImageReader(figure), x, H - y - height, width, height)
        mx, my = x + width * center, H - y - height / 2
        doc.setLineWidth(2)
        doc.setStrokeColor(HexColor(ORANGE))
        doc.line(mx + 12, my, mx - 12, my)
        doc.line(mx - 12, my, mx - 6, my + 5)
        doc.line(mx - 12, my, mx - 6, my - 5)
        text(PAD, y + height / 2 - 4, "HOLD FAST", 8, BLUE, True)
        text(PAD, y + height / 2 + 11, _part(step["a"]), 10, BLUE, True)
        text(W - PAD, y + height / 2 - 4, "SKUB PÅ", 8, ORANGE, True, "right")
        text(W - PAD, y + height / 2 + 11, _part(step["b"]), 10, ORANGE, True, "right")
        return y + height + 6

    y = new_page()
    text(PAD, y + 18, f"{len(steps)} trin til samling", 22, NAVY, True)
    count = _qty(plan["count"], "del", "dele")
    text(W - PAD, y + 17, f"{count}  /  {len(pairs)} fladepar", 11, BLUE, True, "right")
    y += 39
    intro = []
    if guide["engraved"]:
        intro.append("Sæt 1 mod 1, 2 mod 2 osv. En del kan have flere numre på samme side. Stregen står under tallet.")
    if any(len(step["matches"]) > 1 for step in steps):
        intro.append("Ret alle par i det viste trin ind, før du skubber delene sammen.")
    if plan["packs"]:
        intro.append(
            "Sæt løse plugs halvvejs i den blå del først. Målene angiver diameter og fuld længde i mm."
        )
    if len(guide["groups"]) > 1:
        intro.append(
            "Originalen har adskilte dele. Saml hver gruppe for sig. Der er ingen nye tapper på tværs af mellemrummet."
        )
    if guide["unmarked"]:
        intro.append(
            "Rækker med * har for lidt plads til indgravering. Brug delnumrene og tegningen på disse flader."
        )
    if plan["missing"]:
        intro.append("Flader uden tapper skal fastgøres separat.")
    for line in intro:
        text(PAD, y, line, 9.5, SLATE)
        y += 13
    rule(y + 1)
    y += 14
    for step_number, step in enumerate(steps, 1):
        if report:
            report(
                88 + int(9 * step_number / len(steps)),
                f"Samlevejledning · trin {step_number} af {len(steps)}",
            )
        ids = step["matches"]
        # Keep each diagram with its complete list whenever it fits on one page.
        needed = 141 + 19 * len(ids)
        if y + min(needed, 141 + 19 * 31) > H - 45:
            y = new_page()
        y = heading(step_number, step, y)
        for k, index in enumerate(ids):
            if y + 21 > H - 45:
                y = heading(step_number, step, new_page(), True)
            pair = pairs[index]
            a, b = pair["parts"]
            pins = [plan["joints"][p] for p in pair["joints"]]
            box(PAD, y, WIDTH, 18, "#f1f5f8" if k % 2 == 0 else "#f8fafc", 2)
            tag = pair["number"]
            for x, part, color in ((PAD + 8, a, BLUE), (PAD + 175, b, ORANGE)):
                text(x, y + 12, tag + (" *" if tag in guide["unmarked"] else ""), 10, color, True)
                if pair["label"]:
                    rule(y + 14, x, doc.stringWidth(tag, "Helvetica-Bold", 10), color)
                text(x + 49, y + 12, f"Del {part:03}  /  Plade {plate(part - 1)}", 9, color, True)
            label = "Uden tapper"
            if pins:
                p = pins[0]
                if p["loose"]:
                    label = (
                        _qty(len(pins), "løs plug", "løse plugs")
                        + f"   Ø{_size(p['diameter'])} x {_size(2 * p['depth'])} mm"
                    )
                else:
                    label = _qty(len(pins), "fast tap", "faste tapper")
            text(W - PAD - 8, y + 12, label, 9, NAVY, align="right")
            y += 19
        y += 14

    if plan["packs"]:
        if y + 66 > H - 44:
            y = new_page()
        text(PAD, y + 16, "Løse plugs", 15, NAVY, True)
        y += 31
        for index, pack in enumerate(plan["packs"]):
            if y + 20 > H - 45:
                y = new_page()
            text(
                PAD,
                y + 11,
                f"Plugs {index + 1:03}   /   Plade {plate(plan['count'] + index)}",
                10,
                BLUE,
                True,
            )
            text(
                W - PAD,
                y + 11,
                f"{pack['qty']} stk.   Ø{_size(pack['diameter'])} x {_size(2 * pack['depth'])} mm",
                10,
                NAVY,
                align="right",
            )
            y += 20
    doc.save()
