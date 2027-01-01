"""Settings, all read from environment variables. Locations are mandatory and have no default value."""
import os
import re
import zoneinfo
from dataclasses import dataclass

LOCATIONS = {
    'PHOTOS': 'photo library, which only ever receives final files',
    'IMPORTS': 'extracted exports, one folder per import',
    'STATE': 'plans, decisions, journals, registry and hashes',
    'THUMBNAILS': 'thumbnail cache, can be emptied',
}
# Words used in the names of the folders proposed in the library.
LABELS = {
    'LABEL_MISC': 'misc',           # 2024/2024-01_misc
    'LABEL_TO_SORT': 'to_sort',     # 2024/2024-01_misc/to_sort
    'LABEL_UNNAMED': 'unnamed',     # 2024/2024-05-01_unnamed
    'LABEL_UNDATED': 'undated',     # 2024/undated
    'LABEL_NO_YEAR': 'no_year',     # no_year/undated
}


class InvalidConfig(Exception):
    pass


@dataclass(frozen=True)
class Config:
    photos: str
    imports: str
    state: str
    thumbnails: str
    label_misc: str
    label_to_sort: str
    label_unnamed: str
    label_undated: str
    label_no_year: str
    event_min_files: int
    tz: zoneinfo.ZoneInfo

    @property
    def registry(self):
        return os.path.join(self.state, 'registry.jsonl')

    @property
    def hashes(self):
        return os.path.join(self.state, 'hashes.json')


def load(env=os.environ):
    missing = [f'{v} ({d})' for v, d in LOCATIONS.items() if not env.get(v)]
    if missing:
        raise InvalidConfig('Missing environment variables: ' + ', '.join(missing))
    relative = [v for v in LOCATIONS if not os.path.isabs(env[v])]
    if relative:
        raise InvalidConfig('Absolute paths expected: ' + ', '.join(relative))
    real = {v: os.path.realpath(env[v]) for v in LOCATIONS}
    inside = [v for v in LOCATIONS if v != 'PHOTOS' and os.path.commonpath([real[v], real['PHOTOS']]) == real['PHOTOS']]
    if inside:
        raise InvalidConfig('Must be outside PHOTOS: ' + ', '.join(inside))
    labels = {v: env.get(v) or d for v, d in LABELS.items()}
    bad = [v for v, x in labels.items() if not re.fullmatch(r'[\w-]+', x)]
    if bad:
        raise InvalidConfig('Only letters, digits, _ and - are allowed: ' + ', '.join(bad))
    event_min_files = env.get('EVENT_MIN_FILES') or '20'
    if not re.fullmatch(r'[1-9][0-9]{0,5}', event_min_files):
        raise InvalidConfig('Whole number of at least 1 expected: EVENT_MIN_FILES')
    try:
        tz = zoneinfo.ZoneInfo(env.get('TZ') or 'UTC')
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        raise InvalidConfig('Unknown time zone: TZ') from None
    return Config(**{v.lower(): env[v] for v in LOCATIONS}, **{v.lower(): x for v, x in labels.items()},
                  event_min_files=int(event_min_files), tz=tz)


def prepare(cfg):
    """Creates the working folders on a new volume. Never PHOTOS: when absent, a mount is missing."""
    for d in (cfg.imports, cfg.state, cfg.thumbnails):
        os.makedirs(d, exist_ok=True)
