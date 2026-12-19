"""A small progress bar with rate and ETA, on stderr (no dependencies).

    bar = Progress(total, 'extract', unit='frames')
    for ...:
        bar.update(1, extra='42 MB/s')
        bar.write('a message line')     # printed above the bar
    bar.close()

Nothing is shown for work that finishes within DELAY seconds, so quick runs
stay quiet. On a terminal the bar redraws in place (at most 5 times a
second); when stderr is a file or pipe it prints a plain line every
LOG_EVERY seconds instead, so logs (`2>&1 | tee extract.log`) stay readable.
Thread-safe: update() may be called from worker callbacks.
"""
import sys
import threading
import time

DELAY = 2.0
REDRAW = 0.2
LOG_EVERY = 30.0
WIDTH = 28


def _hms(sec):
    sec = int(max(0, sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f'{h}:{m:02d}:{s:02d}' if h else f'{m}:{s:02d}'


class Progress:
    def __init__(self, total, label, unit='', stream=None):
        self.total = max(0, int(total))
        self.label = label
        self.unit = unit
        self.stream = stream or sys.stderr
        self.tty = hasattr(self.stream, 'isatty') and self.stream.isatty()
        self.done = 0
        self.extra = ''
        self.t0 = time.time()
        self.last_draw = 0.0
        self.shown = False
        self.lock = threading.Lock()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def add_total(self, n):
        with self.lock:
            self.total += int(n)

    def update(self, n=1, extra=None):
        with self.lock:
            self.done += n
            if extra is not None:
                self.extra = extra
            now = time.time()
            if now - self.t0 < DELAY:
                return
            if self.tty and now - self.last_draw >= REDRAW:
                self._draw(now)
            elif not self.tty and now - self.last_draw >= LOG_EVERY:
                self.stream.write(self._line(now) + '\n')
                self.stream.flush()
                self.last_draw = now
                self.shown = True

    def write(self, msg):
        """Print a message line without breaking the bar."""
        with self.lock:
            if self.tty and self.shown:
                self.stream.write('\r\033[K')
            self.stream.write(msg + '\n')
            if self.tty and self.shown:
                self._draw(time.time())
            self.stream.flush()

    def close(self):
        with self.lock:
            if self.shown:
                now = time.time()
                if self.tty:
                    self.stream.write('\r\033[K')
                self.stream.write(self._line(now, final=True) + '\n')
                self.stream.flush()

    def _line(self, now, final=False):
        el = now - self.t0
        frac = self.done / self.total if self.total else 1.0
        rate = self.done / el if el > 0 else 0.0
        fill = int(WIDTH * min(1.0, frac))
        bar = '#' * fill + '.' * (WIDTH - fill)
        unit = f' {self.unit}' if self.unit else ''
        if final:
            tail = f'done in {_hms(el)}'
        elif rate > 0 and self.total:
            tail = f'ETA {_hms((self.total - self.done) / rate)}'
        else:
            tail = 'ETA ?'
        speed = f'{rate:.1f}/s' if rate < 100 else f'{rate:.0f}/s'
        extra = f'  {self.extra}' if self.extra else ''
        return (f'{self.label} [{bar}] {100 * frac:3.0f}% {self.done}/{self.total}{unit} '
                f'{speed}{extra}  {tail}')

    def _draw(self, now):
        self.stream.write('\r\033[K' + self._line(now))
        self.stream.flush()
        self.last_draw = now
        self.shown = True
