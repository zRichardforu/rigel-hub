"""Persistent active budgets and state-sensitive repeated-action protection."""
import hashlib
import json
import re
import time


class ActiveBudget:
    def __init__(self, seconds, consumed=0):
        self.seconds = seconds
        self.consumed = float(consumed)
        self.started = time.monotonic()
        self.paused = 0.0
        self.pause_started = None
        self.previous_paused = 0.0

    @property
    def elapsed(self):
        now=time.monotonic()
        live_pause=now-self.pause_started if self.pause_started is not None else 0
        return self.consumed + now - self.started - self.paused - live_pause

    @property
    def total_paused(self):
        return self.previous_paused+self.paused+(time.monotonic()-self.pause_started if self.pause_started is not None else 0)

    @property
    def remaining(self):
        return max(0.0, self.seconds - self.elapsed)


class NoProgressGuard:
    """Block repeated equivalent probes only while the workspace is unchanged."""
    def __init__(self, records=None):
        self.records = dict(records or {})

    @staticmethod
    def signature(name, args):
        command = str(args.get('command', '')).strip()
        if name in ('run_command', 'run_tests'):
            command = re.sub(r'\s+', ' ', command)
            if re.search(r'(?:^|[;&|]\s*)(?:g\+\+|gcc|clang\+\+|clang|c\+\+) (?:--version|-v)\b', command) and not re.search(r'\bcmake\b|\bninja\b|\bmake\b| -o |\.cpp\b',command):
                return 'probe:compiler-version'
            if re.fullmatch(r'(?:ls(?: -[alh]+)*|find \. -maxdepth [12](?: -type f)?)', command):
                return 'probe:workspace-list'
            command = re.sub(r'^(?:command -v|which|type -p) ', 'available:', command)
            return name + ':' + command
        return name + ':' + json.dumps(args, sort_keys=True, ensure_ascii=False)

    def check(self, name, args, fingerprint):
        key = hashlib.sha256((fingerprint + ':' + self.signature(name, args)).encode()).hexdigest()
        count = self.records.get(key, 0) + 1
        self.records[key] = count
        # Keep durable state bounded even during long sessions.
        if len(self.records) > 256:
            self.records = dict(list(self.records.items())[-256:])
        if count >= 3:
            raise RuntimeError('No progress: equivalent operation already attempted twice against the unchanged workspace. Use established tool results, create or modify required files, or explain the missing dependency. A successful probe is not task progress.')
