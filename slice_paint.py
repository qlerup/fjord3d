"""Bounded conversion between the editor and Studio's paint_color trees.

Leaf nibbles store 0 (inherited), 4, 8, 0C, 1C, … for filament indices.
Interior nodes follow their children, with split count in the low two bits
and the starting vertex in the high two. Never pass an opaque tree to Studio.
"""
import re

MAX_PAINT = 250_000
MAX_DETAIL = 2_500_000
MAX_DEPTH = 10
_INVALID = "Ugyldig eller for detaljeret farvemaling i projektet."


def code(number):
    if type(number) is not int or not 1 <= number <= 18:
        raise ValueError("Ugyldigt malingsfilament.")
    return str(number * 4) if number < 3 else f"{number-3:X}C"


def convert(value, count=18, *, default=1, palette=None, used=None, mirror=False):
    """Validate, normalize inherited colors, and optionally renumber a tree."""
    def leaf(n):
        if not 1 <= n <= count:
            raise ValueError("Farven mangler i filamentlisten.")
        if used is not None:
            used.add(n)
        if palette is not None:
            n = palette.get(n)
            code(n)
        return n

    if type(value) is int:
        return leaf(value)
    if not isinstance(value, str) or len(value) > 160_000 or not re.fullmatch("[0-9A-F]+", value):
        raise ValueError(_INVALID)
    end = len(value)

    def pop():
        nonlocal end
        if not end:
            raise ValueError(_INVALID)
        end -= 1
        return int(value[end], 16)

    def decode(depth):
        node = pop()
        splits, start = node & 3, node >> 2
        if not splits:
            return leaf(default if start == 0 else start if start < 3 else 3 + pop())
        if depth >= MAX_DEPTH or start == 3 or (splits == 3 and start):
            raise ValueError(_INVALID)
        children = [decode(depth + 1) for _ in range(splits + 1)][::-1]
        if all(c == children[0] for c in children) and type(children[0]) is int:
            return children[0]
        if mirror:
            # trimesh reverses [A,B,C] on a reflection. For a four-way
            # subdivision the centre child reverses its first two corners.
            if splits != 3:
                raise ValueError("Denne importerede detaljemaling kan ikke spejles uden farvetab.")
            return children
        return "".join(code(c) if type(c) is int else c for c in children) + f"{node:X}"

    tree = decode(0)
    if end:
        raise ValueError(_INVALID)
    if not mirror or type(tree) is int:
        return tree

    def flip(t, order):
        if type(t) is int:
            return code(t)
        # Each corner child retains its parent's A/B/C indexing. The
        # centre is indexed by the edges AB, BC, CA (opposite C, A, B).
        middle = tuple((order[(i+2) % 3]+1) % 3 for i in range(3))
        return "".join(flip(t[i], order) for i in order) + flip(t[3], middle) + "3"
    return flip(tree, (2, 1, 0))


def validate(layers, count):
    if not isinstance(layers, list) or not 1 <= len(layers) <= 32 or not all(isinstance(p, dict) for p in layers):
        raise ValueError("Ugyldig maling på pladens modeller.")
    if sum(map(len, layers)) > MAX_PAINT:
        raise ValueError("Der er plads til 250.000 malede trekanter pr. plade.")
    budget = MAX_DETAIL
    for layer in layers:
        for index, value in layer.items():
            if not isinstance(index, str) or not re.fullmatch("0|[1-9][0-9]{0,7}", index):
                raise ValueError("Farvevalget passer ikke til modellen.")
            if isinstance(value, str):
                budget -= len(value)
                if budget < 0:
                    raise ValueError(_INVALID)
            convert(value, count)


def support_layers(layers, size):
    if not isinstance(layers, list) or len(layers) != size:
        raise ValueError("Der mangler supportvalg for en model.")
    result = []
    for layer in layers:
        if not isinstance(layer, dict) or layer.get("type") not in (
                "normal(auto)", "tree(auto)", "normal(manual)", "tree(manual)"):
            raise ValueError("Ugyldig supporttype.")
        item = {"type": layer["type"], "faces": layer.get("faces", {})}
        if layer.get("typed") is True:
            item["typed"] = True
        if "brace_gap" in layer:
            gap = layer["brace_gap"]
            if type(gap) not in (int, float) or not .1 <= gap <= .5:
                raise ValueError("Afstanden til stabilisering skal være 0,10–0,50 mm.")
            item["brace_gap"] = gap
        result.append(item)
    validate([item["faces"] for item in result], 5)
    for item in result:
        if not item.get("typed"):
            for value in item["faces"].values():
                convert(value, 5, palette={1:1, 2:2, 3:3, 5:5})
    return result


def split_supports(layers):
    """Compile typed brush leaves to Studio enforcers and blockers per pass."""
    if not layers:
        return layers, None
    primary, secondary = [], []
    mixed = False
    for layer in layers:
        faces, kind = layer["faces"], layer["type"]
        used = set()
        for value in faces.values():
            convert(value, 5, used=used)
        if 5 in used:
            # The physical brace occupies this region in both Studio passes.
            faces = {k: convert(v, 5, palette={1:1, 2:2, 3:3, 4:4, 5:3}) for k,v in faces.items()}
        if not layer.get("typed"):
            used.clear()
        both = 2 in used and 4 in used
        mixed |= both
        if 4 in used:
            kind = kind.replace("normal", "tree")
        elif 2 in used:
            kind = kind.replace("tree", "normal")
        # Only the main pass may create automatic supports. Opposite brush
        # regions are blockers, including inside the same source triangle.
        if both:
            secondary.append(dict(type="normal(manual)", faces={
                key: convert(v, 4, palette={1:1, 2:2, 3:3, 4:3}) for key, v in faces.items()}))
        else:
            secondary.append(dict(type="normal(manual)", faces={}))
        if 4 in used:
            faces = {key: convert(v, 4, palette={1:1, 2:3, 3:3, 4:2}) for key, v in faces.items()}
        primary.append(dict(type=kind, faces=faces))
    return primary, secondary if mixed else None


def support_code(value):
    # The editor reserves 1 for erasing. Studio uses state 0 for untouched
    # triangles, 1 for enforcers and 2 for blockers. Keep split nodes intact.
    raw = code(value) if type(value) is int else value
    return re.sub("0C|8|4", lambda m: {"4": "0", "8": "4", "0C": "8"}[m[0]], raw)


def merge(mesh, layers, count, palette=None):
    """Apply validated per-model assignments to a server-built mesh in order."""
    validate(layers, count)
    sizes = mesh.metadata.get("part_counts", [len(mesh.faces)])
    if len(layers) != len(sizes) or sum(sizes) != len(mesh.faces):
        raise ValueError("Farvevalget passer ikke til pladens modeller.")
    mirrored = mesh.metadata.get("mirrored_ranges", [])
    colors = {}
    offset = 0
    for size, layer in zip(sizes, layers):
        for key, value in layer.items():
            index = int(key)
            if index >= size:
                raise ValueError("Farvevalget passer ikke til modellen.")
            face = offset + index
            reverse = isinstance(value, str) and any(a <= face < b for a, b in mirrored)
            colors[face] = convert(value, count, palette=palette, mirror=reverse)
        offset += size
    return colors
