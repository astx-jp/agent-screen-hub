"""Sanitize selected data before it crosses into the common history."""
import re
from pathlib import Path

REDACTED = '[redacted]'
SECRET_KEY = re.compile(r'(?i)(authorization|cookie|password|passwd|secret|token|api[_-]?key|credential|private[_-]?key)')
PATTERNS = [
    (re.compile(r'(?im)(\b(?:Authorization|Cookie|Set-Cookie)\s*:\s*)[^\r\n]+'), r'\1[redacted]'),
    (re.compile(r"(?i)([\w.-]*(?:authorization|cookie|password|passwd|secret|token|api[_-]?key|credential)[\w.-]*[\s\"']*[:=]\s*)([\"'])(.*?)\2", re.S), r'\1[redacted]'),
    (re.compile(r'-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|$)', re.S), REDACTED),
    (re.compile(r'(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9+/_.=~%-]+'), REDACTED),
    (re.compile(r'\b(?:sk-[A-Za-z0-9_-]{8,}|(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{8,}|AKIA[A-Z0-9]{16}|xox[baprs]-[A-Za-z0-9-]+)\b'), REDACTED),
    (re.compile(r'\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b'), REDACTED),
    (re.compile(r'(?i)([\w.-]*(?:authorization|cookie|password|passwd|secret|token|api[_-]?key|credential)[\w.-]*[\s"\']*[:=][\s"\']*)(?:[^\s,;"\'}]+)'), r'\1[redacted]'),
    (re.compile(r'[\w.+%-]+@[\w.-]+\.[A-Za-z]{2,}'), '[email]'),
    (re.compile(r'(?i)(https?://)[^/\s:@]+:[^/\s@]+@'), r'\1[redacted]@'),
    (re.compile(r'/Users/[^/\s"\'<>]+|/home/[^/\s"\'<>]+|[A-Za-z]:\\Users\\[^\\\s"\'<>]+'), '[home]'),
    # Claude project directory names encode absolute paths with hyphens.
    (re.compile(r'-(?:Users|home)-[^/\s"\'<>]+'), '[project]'),
]

class Policy:
    def __init__(self, include_body=False, paths='home', names='keep'):
        if paths not in {'home', 'mask'} or names not in {'keep', 'mask'}:
            raise ValueError('invalid privacy policy')
        self.include_body, self.paths, self.names = include_body, paths, names

    def text(self, value):
        value = str(value)
        home = str(Path.home())
        if home != '/':
            value = value.replace(home, '[home]')
        for pattern, replacement in PATTERNS:
            value = pattern.sub(replacement, value)
        if self.paths == 'mask':
            value = re.sub(r"(?:\[home\])(?:/[^\s\"'<>;,]*)?|(?<![\w:])/(?:[^\s\"'<>;,]+)|[A-Za-z]:\\[^\s\"'<>;,]+", '[path]', value)
        return value

    def clean(self, value):
        if isinstance(value, dict):
            return {self.text(k): REDACTED if SECRET_KEY.search(str(k)) else self.clean(v)
                    for k, v in value.items()}
        if isinstance(value, list):
            return [self.clean(v) for v in value]
        if isinstance(value, str):
            return self.text(value)
        if value is None or isinstance(value, (bool, int, float)):
            return value
        return '[unsupported]'

    def path(self, value):
        return '[path]' if self.paths == 'mask' else self.text(value)

    def name(self, value):
        return '[name]' if self.names == 'mask' else self.text(value)

    def manifest(self):
        return {'include_body': self.include_body, 'paths': self.paths, 'names': self.names,
                'redaction_version': '1', 'body': 'collected_redacted' if self.include_body else 'not_collected'}
