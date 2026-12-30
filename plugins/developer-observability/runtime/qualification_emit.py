"""Opt-in producer helper: append only closed qualification receipts.

Call from an independently pinned disposable fixture harness. Caller must
verify the exact running build/runtime contract and actual proof. The emitter
does not observe or act on a UI, enroll sources, retry, or approve releases.
"""
from __future__ import annotations

import os
import fcntl
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path

from collector import qualification as q


class QualificationEmitter:
    def __init__(self, path, *, build, version, contract, producer=None, append_existing=False):
        self.path = Path(path)
        self.common = {'schema': q.SCHEMA, 'suite': q.SUITE, 'origin': 'live',
                       'producer': producer or str(uuid.uuid4()), 'run': str(uuid.uuid4()),
                       'build': build, 'version': version, 'contract': contract}
        self.seen = set()
        self.finished = False
        self.fd = None
        # Refuse access to shared directories. Default exclusive create;
        # explicit append permits multiple runs in one enrolled private source.
        parent = self.path.parent
        info = parent.stat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or
                stat.S_IMODE(info.st_mode) != 0o700 or parent.is_symlink()):
            raise ValueError('qualification emitter needs a private 0700 directory')
        row = self._row('manifest', required=list(q.CELLS))
        if q.validate(row) is None:
            raise ValueError('invalid qualification identity')
        if type(append_existing) is not bool:
            raise ValueError('explicit append flag required')
        flags = os.O_CREAT | os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
        if not append_existing:
            flags |= os.O_EXCL
        self.fd = os.open(self.path, flags, 0o600)
        try:
            self._write(row)
        except Exception:
            self.close()
            raise

    def _row(self, kind, **fields):
        return {**self.common, 'kind': kind,
                'ts': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'), **fields}

    def _write(self, row):
        if self.fd is None or q.validate(row) is None:
            raise ValueError('invalid qualification receipt')
        line = (q.encode(row) + '\n').encode()
        if len(line) > 8192:
            raise ValueError('qualification receipt exceeds cap')
        # Explicit shared append is permitted only to the same private regular
        # file. Different producers retain independent immutable run UUIDs.
        fd = self.fd
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            info = os.fstat(fd)
            named = self.path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600
                    or (info.st_dev, info.st_ino) != (named.st_dev, named.st_ino)
                    or info.st_size + len(line) > 8_000_000
                    or (info.st_size and os.pread(fd, 1, info.st_size-1) != b'\n')):
                raise ValueError('qualification source unavailable or incomplete')
            # One line; no replay on partial write. Collector holds partial
            # final rows rather than treating them as completed observations.
            if os.write(fd, line) != len(line):
                raise OSError('partial qualification receipt')
            os.fsync(fd)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)

    def cell(self, cell, *, target, observed, receipt, independent, proof, facts, blocked=None):
        if self.finished or cell in self.seen:
            raise ValueError('one observation per cell; no automatic replay')
        row = self._row('cell', cell=cell, target=target, observed=observed, receipt=receipt,
                        independent=independent, proof=proof, facts=facts, blocked=blocked)
        self._write(row)
        self.seen.add(cell)

    def finish(self):
        if self.finished:
            raise ValueError('already finished')
        self._write(self._row('finish'))
        self.finished = True
        self.close()

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
