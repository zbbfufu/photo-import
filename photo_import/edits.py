"""Edited versions made by Google Photos ("IMG-edited.jpg"): finds their original and how they differ from it."""
import os

from PIL import Image, ImageChops, ImageOps, ImageStat

from . import thumbnails
from .plan import EDITED, nfc

KINDS = ('same', 'retouched', 'rotated', 'cropped', 'unknown')
# The original of an edited photo can have another extension.
EXTENSIONS = ('.heic', '.jpg', '.jpeg', '.png', '.dng', '.mp.jpg', '.mp4', '.mov')


def find_pairs(files):
    """{index of an edited version: index of its original}, among the files of a plan."""
    index = {nfc(l['source']).lower(): i for i, l in enumerate(files)}
    pairs = {}
    for i, l in enumerate(files):
        stem, ext = os.path.splitext(nfc(l['source']))
        original = EDITED.sub('', stem).lower()
        if original != stem.lower():
            j = next((index[original + x] for x in (ext.lower(), *EXTENSIONS) if original + x in index), None)
            if j is not None:
                pairs[i] = j
    return pairs


def _cache(cache, edited, original):
    return os.path.join(cache, edited['md5'][:2], f"{edited['md5']}-{original['md5']}.kind")


def known_kind(cache, edited, original):
    try:
        with open(_cache(cache, edited, original)) as f:
            kind = f.read()
    except FileNotFoundError:
        return None
    return kind if kind in KINDS else None


def _ratio(path):
    """Width / height as displayed; only reads the header."""
    with Image.open(path) as im:
        w, h = im.size
        return h / w if im.getexif().get(0x112, 1) >= 5 else w / h


def compare(root, cache, edited, original):
    """Kind of difference, computed on the thumbnails and cached."""
    kind = known_kind(cache, edited, original)
    if kind:
        return kind
    try:
        paths = [os.path.join(root, l['source']) for l in (edited, original)]
        small = []
        for p, l in zip(paths, (edited, original)):
            with Image.open(thumbnails.render(p, cache, l['md5'], 'thumbnail')) as im:
                small.append(ImageOps.exif_transpose(im).convert('RGB').resize((64, 64)))

        def difference(turn):
            return sum(ImageStat.Stat(ImageChops.difference(small[0], small[1].rotate(turn))).mean) / 3
        straight, turned = difference(0), min(difference(t) for t in (90, 180, 270))
        if turned < 8 and turned < straight * .6:
            kind = 'rotated'
        elif abs(_ratio(paths[0]) / _ratio(paths[1]) - 1) > .02:
            kind = 'cropped'
        else:
            kind = 'same' if straight < 5 else 'retouched'
    except Exception:  # video, unknown format or damaged file
        kind = 'unknown'
    path = _cache(cache, edited, original)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(kind)
    return kind
