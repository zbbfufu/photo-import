"""WebP thumbnails and previews, cached in the thumbnails folder."""
import os
import subprocess
import threading

import pillow_heif
from PIL import Image, ImageOps

pillow_heif.register_heif_opener()
VIDEOS = ('.mp4', '.mov', '.avi', '.mts', '.mpg', '.3gp', '.m4v', '.wmv', '.mp', '.mkv')
SIZES = {'thumbnail': 320, 'preview': 1600}
slots = threading.Semaphore(3)


def is_video(name):
    return name.lower().endswith(VIDEOS)


def render(src, cache, md5, size):
    dst = os.path.join(cache, md5[:2], f'{md5}-{size}.webp')
    if os.path.exists(dst):
        return dst
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = f'{dst}.{threading.get_ident()}.tmp'
    side = SIZES[size]
    with slots:
        try:
            if is_video(src):
                r = subprocess.run(['ffmpeg', '-v', 'error', '-i', 'file:' + src, '-frames:v', '1', '-vf', f'scale={side}:-2',
                                    '-f', 'webp', '-y', tmp], capture_output=True, timeout=60)
                if r.returncode or not os.path.getsize(tmp):
                    raise OSError('unreadable video')
            else:
                with Image.open(src) as im:
                    im.draft('RGB', (side * 2, side * 2))
                    im = ImageOps.exif_transpose(im)
                    im.thumbnail((side, side))
                    im.convert('RGB').save(tmp, 'WEBP', quality=78)
            os.replace(tmp, dst)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    return dst
