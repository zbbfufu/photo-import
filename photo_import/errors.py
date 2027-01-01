"""Errors shown to the user. Texts live in static/<language>.json, so that the interface can translate them by code."""
import json
import os

with open(os.path.join(os.path.dirname(__file__), 'static', 'en.json'), encoding='utf-8') as f:
    TEXTS = json.load(f)


class AppError(Exception):
    def __init__(self, code, **params):
        self.code, self.params = code, params
        super().__init__(TEXTS['error.' + code].format(**params))

    def as_dict(self):
        return {'detail': str(self), 'code': self.code, 'params': self.params}
